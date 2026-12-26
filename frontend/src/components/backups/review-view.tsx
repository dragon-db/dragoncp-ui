import { useState, type ReactNode } from "react";
import {
  IconAlertTriangle,
  IconCircleCheck,
  IconEraser,
  IconInfoCircle,
  IconTrash,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Skeleton } from "@/components/ui/skeleton";
import { FullPath } from "@/components/layout/full-path";
import { SectionCard, SectionEmpty } from "@/components/layout/section-card";
import { LinkIcon, VersionLine } from "@/components/backups/index-bits";
import { LeftoversPop } from "@/components/backups/leftovers-dialog";
import { useBackupReview } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { plural } from "@/lib/media-index-format";
import { ago } from "@/lib/time";
import { cn } from "@/lib/utils";
import type { IndexVersion, Leftover, ReviewGroup } from "@/lib/backup-types";

const FIRST_ROWS = 15;
const TICK = "max-sm:after:-inset-3";

function leadSentence(versions: number, leftovers: number): string {
  const parts = [
    versions ? plural(versions, "backup") : null,
    leftovers ? plural(leftovers, "untracked leftover") : null,
  ].filter(Boolean);
  return `${parts.join(" and ")} require review.`;
}

/**
 * Review tab: versions with no clean restore place, duplicates of the library
 * file, and leftovers on the backup disk.
 */
export function ReviewView({
  testMode,
  onOpenVersion,
  onDeleteVersions,
  onOpenRun,
}: {
  testMode: boolean;
  onOpenVersion: (version: IndexVersion) => void;
  onDeleteVersions: (captureIds: string[], seen: Record<string, string>) => void;
  onOpenRun: (runId: string) => void;
}) {
  const review = useBackupReview();

  if (review.isLoading) {
    return (
      <div className="flex flex-col gap-4">
        <Skeleton className="h-12 w-full rounded-xl" />
        <Skeleton className="h-56 w-full rounded-xl" />
        <Skeleton className="h-56 w-full rounded-xl" />
      </div>
    );
  }

  if (!review.data) {
    return (
      <SectionCard label="Review">
        <SectionEmpty
          icon={IconAlertTriangle}
          title="Could not load the review"
          hint={errorText(review.error, "The server did not answer.")}
          action={
            <Button variant="outline" onClick={() => review.refetch()} className="h-9 max-sm:h-11">
              Try again
            </Button>
          }
        />
      </SectionCard>
    );
  }

  const { groups, leftovers, check } = review.data;
  const judged = groups.filter((group) => group.group !== "unknown");
  const unjudged = groups.filter((group) => group.group === "unknown");
  const versionCount = judged.reduce((sum, group) => sum + group.versions.length, 0);
  const unreadable = check.ok === false;

  return (
    <div className="flex flex-col gap-4">
      {unreadable && (
        <Line icon={<IconAlertTriangle className="size-5 flex-none text-amber-400" />} warn>
          {check.summary ?? "The Backups folder could not be read."} This list may be missing
          something.
        </Line>
      )}

      {versionCount + leftovers.length > 0 ? (
        <Line icon={<IconInfoCircle className="size-5 flex-none text-foreground-2" />}>
          {leadSentence(versionCount, leftovers.length)} Nothing is removed automatically.
        </Line>
      ) : (
        !unreadable &&
        !unjudged.length && (
          <SectionCard label="Review">
            <SectionEmpty
              icon={IconCircleCheck}
              title="No issues found"
              hint="Every backup has a valid library target, and no untracked leftovers were found."
            />
          </SectionCard>
        )
      )}

      {[...judged, ...unjudged].map((group) => (
        <GroupCard
          key={group.id}
          group={group}
          onOpenVersion={onOpenVersion}
          onDelete={onDeleteVersions}
        />
      ))}

      {leftovers.length > 0 && (
        <LeftoversCard
          leftovers={leftovers}
          testMode={testMode || review.data.test_mode}
          onOpenRun={onOpenRun}
        />
      )}
    </div>
  );
}

function Line({ icon, warn, children }: { icon: ReactNode; warn?: boolean; children: ReactNode }) {
  return (
    <div
      className={cn(
        "flex items-center gap-3 rounded-xl border px-4 py-3",
        warn ? "border-amber-500/35 bg-amber-500/10 text-amber-200" : "border-border bg-card"
      )}
    >
      {icon}
      <p className="min-w-0 text-[14px] text-pretty break-words">{children}</p>
    </div>
  );
}

function usePicked(listed: string[]) {
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const current = listed.filter((id) => picked.has(id));
  return {
    has: (id: string) => picked.has(id),
    current,
    all: listed.length > 0 && current.length === listed.length,
    toggle: (id: string) =>
      setPicked((before) => {
        const next = new Set(before);
        if (!next.delete(id)) next.add(id);
        return next;
      }),
    toggleAll: () => setPicked(current.length === listed.length ? new Set() : new Set(listed)),
  };
}

function PickBar({
  picked,
  count,
  size,
  allLabel,
  shortAllLabel = "Select all",
  action,
  onAction,
}: {
  picked: ReturnType<typeof usePicked>;
  count: number;
  size: number;
  allLabel: string;
  shortAllLabel?: string;
  action: string;
  onAction: () => void;
}) {
  const ticked = picked.current.length;
  return (
    <div className="flex w-full items-center gap-2.5">
      <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5 px-1 text-[13.5px] font-medium text-foreground max-sm:min-h-10">
        <Checkbox
          checked={picked.all}
          indeterminate={ticked > 0 && !picked.all}
          onCheckedChange={picked.toggleAll}
          aria-label={`${allLabel}, ${count}`}
        />
        <span aria-live="polite" className="truncate tabular-nums">
          {ticked ? (
            `${ticked} of ${count}${size ? ` · ${formatBytes(size)}` : ""}`
          ) : (
            <>
              <span className="sm:hidden">
                {shortAllLabel} ({count})
              </span>
              <span className="hidden sm:inline">
                {allLabel} ({count})
              </span>
            </>
          )}
        </span>
      </label>
      <Button
        variant={ticked ? "destructive" : "outline"}
        size="sm"
        className="h-9 flex-none px-3 text-[13px] whitespace-nowrap max-sm:h-10 sm:text-[13.5px]"
        disabled={!ticked}
        onClick={onAction}
      >
        <IconTrash className="size-4" />
        {action}
      </Button>
    </div>
  );
}

function ShowAll({ total, onClick }: { total: number; onClick: () => void }) {
  return (
    <div className="border-t border-border/70 px-4 py-2.5">
      <Button
        variant="ghost"
        size="sm"
        className="h-9 text-[13.5px] max-sm:h-11 max-sm:w-full"
        onClick={onClick}
      >
        Show all {total}
      </Button>
    </div>
  );
}

function GroupCard({
  group,
  onOpenVersion,
  onDelete,
}: {
  group: ReviewGroup;
  onOpenVersion: (version: IndexVersion) => void;
  onDelete: (captureIds: string[], seen: Record<string, string>) => void;
}) {
  const [full, setFull] = useState(false);
  const picked = usePicked(group.versions.map((version) => version.capture_id));
  const canPick = group.group !== "unknown";
  const size = group.versions
    .filter((version) => picked.has(version.capture_id))
    .reduce((sum, version) => sum + version.total_size, 0);
  const rows = full ? group.versions : group.versions.slice(0, FIRST_ROWS);

  return (
    <SectionCard
      label={group.label}
      description={group.explain}
      actions={
        <span className="flex items-center gap-2 font-mono text-[13px] text-foreground-2 tabular-nums">
          <LinkIcon group={group.group} className="size-4" />
          {plural(group.versions.length, "version")} · {formatBytes(group.size)}
        </span>
      }
      toolbar={
        canPick && (
          <PickBar
            picked={picked}
            count={group.versions.length}
            size={size}
            allLabel="Select all in this group"
            action="Delete selected"
            onAction={() =>
              onDelete(
                picked.current,
                Object.fromEntries(
                  group.versions
                    .filter((version) => picked.has(version.capture_id))
                    .map((version) => [version.capture_id, version.link.state])
                )
              )
            }
          />
        )
      }
    >
      <ul className="divide-y divide-border/60">
        {rows.map((version) => (
          <li
            key={version.capture_id}
            className={cn(
              "flex items-stretch transition-colors",
              picked.has(version.capture_id) && "bg-brand/[0.07]"
            )}
          >
            {canPick && (
              <div className="flex items-start pt-4 pl-4 lg:items-center lg:pt-0">
                <Checkbox
                  checked={picked.has(version.capture_id)}
                  onCheckedChange={() => picked.toggle(version.capture_id)}
                  aria-label={`Select ${version.display}`}
                  className={TICK}
                />
              </div>
            )}
            <VersionLine version={version} onOpen={onOpenVersion} />
          </li>
        ))}
      </ul>
      {rows.length < group.versions.length && (
        <ShowAll total={group.versions.length} onClick={() => setFull(true)} />
      )}
    </SectionCard>
  );
}

function LeftoversCard({
  leftovers,
  testMode,
  onOpenRun,
}: {
  leftovers: Leftover[];
  testMode: boolean;
  onOpenRun: (runId: string) => void;
}) {
  const [full, setFull] = useState(false);
  const [chosen, setChosen] = useState<Leftover[] | null>(null);
  const removable = leftovers.filter((item) => item.removable);
  const picked = usePicked(removable.map((item) => item.path));
  const ticked = removable.filter((item) => picked.has(item.path));
  const total = leftovers.reduce((sum, item) => sum + item.size, 0);
  const rows = full ? leftovers : leftovers.slice(0, FIRST_ROWS);

  return (
    <SectionCard
      label="Leftovers"
      description="Untracked files or folders in the Backups directory not linked to any backup."
      actions={
        <span className="flex items-center gap-2 font-mono text-[13px] text-foreground-2 tabular-nums">
          <IconEraser className="size-4 flex-none" />
          {plural(leftovers.length, "leftover")}
          {total > 0 && ` · ${formatBytes(total)}`}
        </span>
      }
      toolbar={
        removable.length > 0 && (
          <PickBar
            picked={picked}
            count={removable.length}
            size={ticked.reduce((sum, item) => sum + item.size, 0)}
            allLabel="Select all that can go"
            action="Remove selected"
            onAction={() => setChosen(ticked)}
          />
        )
      }
    >
      <ul className="divide-y divide-border/60">
        {rows.map((item) => (
          <LeftoverRow
            key={item.path}
            item={item}
            ticked={item.removable && picked.has(item.path)}
            onToggle={() => picked.toggle(item.path)}
          />
        ))}
      </ul>
      {rows.length < leftovers.length && (
        <ShowAll total={leftovers.length} onClick={() => setFull(true)} />
      )}
      <LeftoversPop
        chosen={chosen}
        testMode={testMode}
        onClose={() => setChosen(null)}
        onOpenRun={onOpenRun}
      />
    </SectionCard>
  );
}

function LeftoverRow({
  item,
  ticked,
  onToggle,
}: {
  item: Leftover;
  ticked: boolean;
  onToggle: () => void;
}) {
  const [open, setOpen] = useState(false);
  const facts = [
    item.size ? formatBytes(item.size) : "empty",
    item.is_folder && item.files ? plural(item.files, "file") : null,
    item.modified_at ? `last changed ${ago(item.modified_at, { dateAfterDays: 30 })}` : null,
  ].filter(Boolean);

  return (
    <li className={cn("flex items-start gap-3 px-4 py-3", ticked && "bg-brand/[0.07]")}>
      <div className="flex w-4 flex-none pt-1">
        {item.removable && (
          <Checkbox
            checked={ticked}
            onCheckedChange={onToggle}
            aria-label={`Select ${item.path}`}
            className={TICK}
          />
        )}
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
          <span className="text-[14.5px] font-semibold text-foreground">{item.label}</span>
          <span className="text-[13px] text-foreground-2 tabular-nums">{facts.join(" · ")}</span>
        </div>
        {open ? (
          <FullPath value={item.path} className="mt-1.5" />
        ) : (
          <MiddlePath path={item.path} onOpen={() => setOpen(true)} />
        )}
        {!item.removable && item.why_not && (
          <p className="mt-1 text-[13px] text-pretty text-foreground-2">
            It stays for now. {item.why_not}
          </p>
        )}
      </div>
    </li>
  );
}

const TAIL = 22;

function MiddlePath({ path, onOpen }: { path: string; onOpen: () => void }) {
  const cut = Math.max(0, path.length - TAIL);
  return (
    <button
      type="button"
      title={path}
      aria-label={`Show the full path: ${path}`}
      onClick={onOpen}
      className="mt-0.5 flex max-w-full min-w-0 items-center rounded font-mono text-[13px] text-foreground-2 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none max-sm:min-h-10"
    >
      <span className="min-w-0 truncate whitespace-pre">{path.slice(0, cut)}</span>
      <span className="flex-none whitespace-pre">{path.slice(cut)}</span>
    </button>
  );
}
