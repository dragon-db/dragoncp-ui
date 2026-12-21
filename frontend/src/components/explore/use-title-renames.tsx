import { useCallback, useMemo, useState } from "react";
import { toast } from "sonner";
import { RenameAllDialog } from "@/components/explore/rename-all-dialog";
import { RenameDialog } from "@/components/explore/rename-dialog";
import { TmdbLinkDialog } from "@/components/explore/tmdb-link-dialog";
import {
  useCheckTitles,
  useRefreshTitles,
  useRename,
  useRenameAll,
  useRenameAllPlan,
  useRenamePlan,
  useTitleEvents,
  useTitleStatus,
  useTmdbLink,
} from "@/hooks/useRenames";
import { errorText } from "@/lib/api-error";

/**
 * Episode titles for files still named TBA: the last title check, the review
 * of one series or season, the TMDB link for a series Sonarr does not have,
 * and the run over the whole library.
 *
 * Both Explore views offer it. The files it renames are on the media server,
 * so the Local view has it for every title; the Remote view keeps it for the
 * titles it lists, where Sonarr renames its own copy to match.
 */
export function useTitleRenames(mediaType: string, onRenamed?: () => void) {
  // A scope held while its review is open, so the pop-up keeps describing what
  // it opened on if the selection moves behind it.
  const [scope, setScope] = useState<{ folder: string; season: string | null } | null>(null);
  const [tmdbFolder, setTmdbFolder] = useState<string | null>(null);
  const [allOpen, setAllOpen] = useState(false);

  const titleStatus = useTitleStatus(mediaType);
  const status = titleStatus.data?.status;
  const named = titleStatus.data?.named;
  const plan = useRenamePlan(
    mediaType,
    scope?.folder ?? null,
    scope?.season ?? null,
    Boolean(scope)
  );
  const rename = useRename(mediaType);
  const refreshTitles = useRefreshTitles(mediaType);
  const checkTitles = useCheckTitles(mediaType);
  const allPlan = useRenameAllPlan(mediaType, allOpen);
  const renameAll = useRenameAll(mediaType);
  const tmdbLink = useTmdbLink(mediaType);
  const events = useTitleEvents(mediaType);

  /** Every ready episode in the library, for Apply all ready. */
  const readyTotals = useMemo(() => {
    let files = 0;
    let series = 0;
    for (const one of Object.values(status ?? {})) {
      if (one.ready > 0) {
        files += one.ready;
        series += 1;
      }
    }
    return { files, series };
  }, [status]);

  const confirm = useCallback(
    (picks: Array<{ path: string; new_name: string }>) => {
      if (!scope) return;
      rename.mutate(
        { folder: scope.folder, season: scope.season, picks },
        {
          onSuccess: (result) => {
            const text = [result.message, result.sonarr.message].filter(Boolean).join(". ");
            if (result.dry_run || result.failed_count) toast.warning(text);
            else toast.success(text);
            for (const file of result.renamed_files.filter((f) => f.status === "failed")) {
              toast.error(`${file.previous_name} — ${file.message}`);
            }
            setScope(null);
            onRenamed?.();
          },
          onError: (error: unknown) => {
            toast.error(errorText(error, "The rename could not be run."));
          },
        }
      );
    },
    [rename, scope, onRenamed]
  );

  const refreshTitlesOf = useCallback(
    (folder: string) =>
      refreshTitles.mutate(folder, {
        onSuccess: (result) => toast.success(result.message),
        onError: (error: unknown) => toast.error(errorText(error, "Could not refresh the titles.")),
      }),
    [refreshTitles]
  );

  const checkTitlesOf = useCallback(
    (folder?: string) =>
      checkTitles.mutate(folder, {
        onSuccess: () =>
          toast.success(
            folder
              ? "Titles checked"
              : "Checking titles for TV shows and anime. The tags update when it is done."
          ),
        onError: (error: unknown) => toast.error(errorText(error, "Could not check titles.")),
      }),
    [checkTitles]
  );

  const link = useCallback(
    (tmdbId: number | null) => {
      if (!tmdbFolder) return;
      tmdbLink.mutate(
        { folder: tmdbFolder, tmdbId },
        {
          onSuccess: () => {
            toast.success(
              tmdbId === null
                ? "TMDB link removed"
                : "Linked. Its episodes now get titles from TMDB."
            );
            setTmdbFolder(null);
            // Linked from inside the review: show it again with TMDB's titles.
            if (scope) plan.refetch();
          },
          onError: (error: unknown) => toast.error(errorText(error, "Could not link it.")),
        }
      );
    },
    [tmdbFolder, tmdbLink, plan, scope]
  );

  const startAll = useCallback(
    (folders: string[]) =>
      renameAll.mutate(folders, {
        onSuccess: (result) => {
          toast.success(`Renaming ${result.total} series in the background`);
          setAllOpen(false);
        },
        onError: (error: unknown) =>
          toast.error(errorText(error, "Apply all could not be started.")),
      }),
    [renameAll]
  );

  const dialogs = (
    <>
      <RenameDialog
        open={Boolean(scope)}
        plan={plan.data ?? null}
        loading={plan.isPending}
        error={plan.isError ? errorText(plan.error, "Could not work out the new names.") : null}
        submitting={rename.isPending}
        onOpenChange={(open) => {
          if (!open) setScope(null);
        }}
        onConfirm={confirm}
        onFindOnTmdb={() => scope && setTmdbFolder(scope.folder)}
      />

      <TmdbLinkDialog
        open={Boolean(tmdbFolder)}
        mediaType={mediaType}
        folder={tmdbFolder}
        linking={tmdbLink.isPending}
        onOpenChange={(open) => {
          if (!open) setTmdbFolder(null);
        }}
        onLink={link}
      />

      <RenameAllDialog
        open={allOpen}
        plan={allPlan.data ?? null}
        loading={allPlan.isPending}
        error={
          allPlan.isError ? errorText(allPlan.error, "Could not read the last title check.") : null
        }
        submitting={renameAll.isPending}
        onOpenChange={setAllOpen}
        onConfirm={startAll}
      />
    </>
  );

  return {
    /** The last title check of every series, by folder. */
    status,
    /** Episodes still named TBA, counted from the file records. */
    named,
    readyTotals,
    /** Apply all's progress while it runs. */
    progress: events.progress,
    refreshing: refreshTitles.isPending,
    checking: checkTitles.isPending,
    /** A pop-up of this tool is open: the page's own keys stand down. */
    busy: Boolean(scope) || Boolean(tmdbFolder) || allOpen,
    /** Open the review of one series or one of its season folders. */
    review: (folder: string, season: string | null) => setScope({ folder, season }),
    findOnTmdb: (folder: string) => setTmdbFolder(folder),
    reviewAll: () => setAllOpen(true),
    refreshTitlesOf,
    checkTitlesOf,
    dialogs,
  };
}
