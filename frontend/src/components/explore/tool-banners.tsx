import { Link } from "@tanstack/react-router";
import {
  IconFolderExclamation,
  IconRefresh,
  IconSearch,
  IconTag,
  IconTool,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { applyLabel } from "@/lib/rename-types";
import type { TitleStatus } from "@/lib/rename-types";
import { dateTime } from "@/lib/time";
import { cn } from "@/lib/utils";

/**
 * The strips above a file list that say something needs a person: files in a
 * nested folder, and episodes still named TBA. Both Explore views draw them,
 * so they are defined once here.
 */

/**
 * Above the season or episode list, not only in the actions panel: that
 * panel is off screen below `xl`, and a stranded file is the first thing to
 * know about a title, before reading its rows.
 */
export function NestedBanner({
  count,
  scope,
  action = "Repair",
  onRepair,
}: {
  count: number;
  scope: string;
  /** What the button says: the Remote view sends you to the Local view for it. */
  action?: string;
  onRepair: () => void;
}) {
  if (count <= 0) return null;
  const one = count === 1;
  return (
    <div
      role="status"
      aria-label="Files in a nested folder"
      className="flex flex-none flex-wrap items-center gap-x-3 gap-y-2 border-b border-orange-500/30 bg-orange-500/8 px-4 py-2 text-[0.8125rem] text-orange-50/90"
    >
      <IconFolderExclamation className="size-4 flex-none text-orange-300" />
      <span className="min-w-32 flex-1">
        Your media server can’t see {count} nested {one ? "file" : "files"} in this {scope}.
      </span>
      <Button
        variant="outline"
        size="sm"
        className="flex-none border-orange-500/40 text-orange-100 hover:bg-orange-500/12"
        onClick={onRepair}
      >
        <IconTool className="mr-1.5 size-3.5" />
        {action}
      </Button>
    </div>
  );
}

/**
 * Above the file list when episodes here are still named TBA: how many can get
 * their real titles now, how many are still waiting, and the button for each.
 * Built from the file records and the last title check, so it reads no folder
 * and asks Sonarr nothing to appear.
 *
 * The records only know what DragonCP did. When they still list an episode as
 * TBA and a check has found none on disk, the banner says so and points at
 * Check files, which is what records a file renamed outside DragonCP.
 */
export function TitlesBanner({
  tba,
  status,
  season,
  scope,
  refreshing,
  checking,
  onRename,
  onRefresh,
  onCheck,
  onFindOnTmdb,
}: {
  tba: { count: number; ready: number };
  status?: TitleStatus;
  /** The season folder here, when one season is open. */
  season?: string;
  scope: string;
  refreshing: boolean;
  checking: boolean;
  onRename: () => void;
  onRefresh: () => void;
  onCheck: () => void;
  onFindOnTmdb: () => void;
}) {
  if (tba.count <= 0 && tba.ready <= 0) return null;
  const part = season ? status?.seasons[season] : undefined;
  const waiting = season
    ? (part?.waiting ?? 0) + (part?.skipped ?? 0)
    : status
      ? status.waiting + status.skipped
      : 0;
  const checked = Boolean(status && status.state !== "clear");
  const foundNone = Boolean(status?.state === "clear" && status.checked_at && tba.count > 0);
  const notInSonarr = status?.state === "not_in_sonarr";
  const plural = (n: number) => (n === 1 ? "episode" : "episodes");

  let text: string;
  if (foundNone) {
    text = `The file records list ${tba.count} ${plural(tba.count)} in this ${scope} as still named TBA, but the last check found none on disk. Check again.`;
  } else if (!checked) {
    text = `${tba.count} ${plural(tba.count)} still named TBA.`;
  } else if (tba.ready > 0) {
    text = `${tba.ready} ${plural(tba.ready)} can get ${tba.ready === 1 ? "its" : "their"} real title${tba.ready === 1 ? "" : "s"}`;
    if (waiting > 0) text += ` · ${waiting} still waiting`;
  } else if (notInSonarr) {
    text = `${tba.count} ${plural(tba.count)} still named TBA. This series is not in Sonarr.`;
  } else {
    text = `${waiting || tba.count} ${plural(waiting || tba.count)} still waiting for a title`;
  }

  return (
    <div
      role="status"
      aria-label="Episodes still named TBA"
      className="flex flex-none flex-wrap items-center gap-x-3 gap-y-2 border-b border-violet-500/30 bg-violet-500/8 px-4 py-2 text-[0.8125rem] text-violet-50/90"
    >
      <IconTag className="size-4 flex-none text-violet-300" />
      <span className="min-w-32 flex-1">
        {text}
        {foundNone && (
          <>
            {" "}
            If it still finds none, a file was renamed outside DragonCP:{" "}
            <Link to="/media-index" className="underline underline-offset-2 hover:text-violet-50">
              Check files on Media index
            </Link>{" "}
            records it.
          </>
        )}
        {checked && status?.checked_at && (
          <span className="ml-2 font-mono text-[0.8125rem] text-violet-200/60">
            checked {dateTime(status.checked_at) || "—"}
          </span>
        )}
      </span>
      {!checked ? (
        <Button
          variant="outline"
          size="sm"
          disabled={checking}
          className="flex-none border-violet-500/40 text-violet-100 hover:bg-violet-500/12"
          onClick={onCheck}
        >
          <IconSearch className="mr-1.5 size-3.5" />
          {checking ? "Checking…" : "Check titles"}
        </Button>
      ) : (
        <>
          {notInSonarr && tba.ready === 0 && (
            <Button
              variant="outline"
              size="sm"
              className="flex-none border-violet-500/40 text-violet-100 hover:bg-violet-500/12"
              onClick={onFindOnTmdb}
            >
              <IconSearch className="mr-1.5 size-3.5" />
              Find titles on TMDB
            </Button>
          )}
          <Button
            variant="ghost"
            size="sm"
            disabled={refreshing}
            className="flex-none text-violet-100 hover:bg-violet-500/12"
            title={
              notInSonarr
                ? "Ask TMDB again"
                : "Ask Sonarr to fetch fresh titles for this series, then check again"
            }
            onClick={onRefresh}
          >
            <IconRefresh className={cn("mr-1.5 size-3.5", refreshing && "animate-spin")} />
            Refresh titles
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="flex-none border-violet-500/40 text-violet-100 hover:bg-violet-500/12"
            onClick={onRename}
          >
            {tba.ready > 0 ? applyLabel(tba.ready) : "Review"}
          </Button>
        </>
      )}
    </div>
  );
}

/** With Needs titles on: everything ready in the library, and Apply all ready. */
export function TitlesLibraryStrip({
  files,
  series,
  progress,
  checking,
  onRenameAll,
  onCheck,
}: {
  files: number;
  series: number;
  progress: { done: number; total: number } | null;
  checking: boolean;
  onRenameAll: () => void;
  onCheck: () => void;
}) {
  return (
    <div
      role="status"
      aria-label="Titles ready to apply"
      className="flex flex-none flex-wrap items-center gap-x-3 gap-y-2 border-b border-violet-500/30 bg-violet-500/8 px-4 py-2 text-[0.8125rem] text-violet-50/90"
    >
      <IconTag className="size-4 flex-none text-violet-300" />
      <span className="min-w-32 flex-1">
        {progress
          ? `Applying titles… ${progress.done} of ${progress.total} series done`
          : files > 0
            ? `${files} ${files === 1 ? "file" : "files"} in ${series} series can get ${files === 1 ? "its" : "their"} real title${files === 1 ? "" : "s"}`
            : "No titles are ready yet. Check titles asks Sonarr and TMDB again."}
      </span>
      <Button
        variant="ghost"
        size="sm"
        disabled={checking}
        className="flex-none text-violet-100 hover:bg-violet-500/12"
        onClick={onCheck}
      >
        <IconSearch className="mr-1.5 size-3.5" />
        {checking ? "Checking…" : "Check titles"}
      </Button>
      <Button
        variant="outline"
        size="sm"
        disabled={files === 0 || Boolean(progress)}
        className="flex-none border-violet-500/40 text-violet-100 hover:bg-violet-500/12"
        onClick={onRenameAll}
      >
        Apply all ready
      </Button>
    </div>
  );
}
