import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { FileDetailsDialog } from "@/components/explore/file-details-dialog";
import { RepairDialog } from "@/components/explore/repair-dialog";
import { TrackEditDialog, type TrackEditScope } from "@/components/explore/track-edit-dialog";
import { useExploreRepair, useExploreRepairPlan } from "@/hooks/useExplore";
import { useEditJob } from "@/hooks/useMediaTools";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import type { ExploreEpisode, RepairDecision } from "@/lib/explore-types";
import type { FileEntry } from "@/lib/local-files-types";
import { toMs } from "@/lib/time";

/**
 * The tools that change or read a file on the media server itself: Repair for
 * files in a nested folder, Edit tracks, and What's inside. They live in
 * Explore's Local view because none of them asks the remote server anything.
 */

/** "S01E04" out of a file name, for a row label. Empty when the name has none. */
export function episodeCode(name: string): string {
  const found = /S(\d{1,4})E(\d{1,4})/i.exec(name);
  return found ? `S${found[1].padStart(2, "0")}E${found[2].padStart(2, "0")}` : "";
}

/** One file of the Local view, in the shape What's inside reads. Only this side is read. */
function asEpisode(entry: FileEntry, flat: boolean): ExploreEpisode {
  const found = flat ? null : /S(\d{1,4})E(\d{1,4})/i.exec(entry.name);
  const modified = toMs(entry.modified);
  return {
    label: "LOCAL_ONLY",
    code: found ? episodeCode(entry.name) : entry.name,
    season: found ? Number(found[1]) : null,
    episode: found ? Number(found[2]) : null,
    renamed: false,
    remote_name: null,
    remote_size: null,
    remote_mtime: null,
    remote_path: null,
    local_name: entry.name,
    local_size: entry.size,
    local_mtime: modified === null ? null : Math.floor(modified / 1000),
    local_path: entry.path,
    absolute_number: null,
  };
}

/** The files Edit tracks opens on, from rows of the Local view. */
export function trackScopeOf(title: string, label: string, files: FileEntry[]): TrackEditScope {
  const codes: Record<string, string> = {};
  for (const file of files) {
    const code = episodeCode(file.name);
    if (code) codes[file.path] = code;
  }
  return { title, label, paths: files.map((file) => file.path), codes };
}

export function useLocalTools(library: string, onChanged: () => void) {
  const queryClient = useQueryClient();
  const flat = library === "movies";

  /* ---- what's inside one file ---- */

  // The file outlives `open` so the window keeps its content while it closes.
  const [details, setDetails] = useState<{ title: string; entry: FileEntry } | null>(null);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const openDetails = useCallback((title: string, entry: FileEntry) => {
    setDetails({ title, entry });
    setDetailsOpen(true);
  }, []);

  /* ---- edit tracks ---- */

  const [editScope, setEditScope] = useState<TrackEditScope | null>(null);
  const [editOpen, setEditOpen] = useState(false);
  const [editKey, setEditKey] = useState(0);
  const [editJobId, setEditJobId] = useState<string | null>(null);
  // Set when the window is opened to make an earlier edit again: "last", or
  // that edit's id. See `reapplyJob` on the dialog.
  const [editReapply, setEditReapply] = useState<string | null>(null);
  const openEditTracks = useCallback((scope: TrackEditScope, reapply: string | null = null) => {
    setEditScope(scope);
    setEditReapply(reapply);
    setEditKey((key) => key + 1);
    setEditOpen(true);
  }, []);

  // A track edit carries on after its window closes: say when it ends, and
  // read the folder again so the files show their new size.
  const editJob = useEditJob(editJobId);
  const editRunning = editJob.data?.status === "running" ? editJobId : null;
  const editAnnounced = useRef<string | null>(null);
  useEffect(() => {
    const job = editJob.data;
    if (!job || job.status === "running" || editAnnounced.current === job.id) return;
    editAnnounced.current = job.id;
    if (!editOpen) {
      const say = job.status === "done" ? toast.success : toast.warning;
      say(job.summary ?? "Track edit finished", { description: job.folder });
    }
    void queryClient.invalidateQueries({ queryKey: ["explore"] });
    void queryClient.invalidateQueries({ queryKey: ["media-tools", "edit-history"] });
    void queryClient.invalidateQueries({ queryKey: ["media-tools", "edit-preview"] });
    onChanged();
  }, [editJob.data, editOpen, queryClient, onChanged]);

  /* ---- repair: files in a nested folder ---- */

  const [repairScope, setRepairScope] = useState<{ folder: string; season: string | null } | null>(
    null
  );
  // Which copy to keep, for the files whose place is already taken. Cleared
  // with the pop-up, so a choice made in one scope cannot leak into the next.
  const [repairChoices, setRepairChoices] = useState<Record<string, RepairDecision>>({});
  const repairPlan = useExploreRepairPlan(
    library,
    repairScope?.folder ?? null,
    repairScope?.season
  );
  const repair = useExploreRepair(library);

  const confirmRepair = useCallback(() => {
    if (!repairScope) return;
    repair.mutate(
      { folder: repairScope.folder, season: repairScope.season, decisions: repairChoices },
      {
        onSuccess: (result) => {
          const parts = [];
          if (result.moved_count) parts.push(`moved ${result.moved_count} back into place`);
          if (result.deleted_count)
            parts.push(
              `removed ${result.deleted_count} redundant (${formatBytes(result.freed_size)} freed)`
            );
          if (result.replaced_count) parts.push(`replaced ${result.replaced_count}`);
          // Test mode rehearses a repair: the same report, nothing moved.
          const rehearsal = result.dry_run ? "Test mode — nothing was moved. Would have: " : "";
          toast.success(
            rehearsal +
              (parts.join(", ") || "Nothing needed doing") +
              (result.failed_count ? ` — ${result.failed_count} could not be done` : "")
          );
          if (result.failed_count) {
            for (const failure of result.failed) {
              toast.error(`${failure.relative_path.split("/").pop()} — ${failure.error}`);
            }
          }
          setRepairScope(null);
          setRepairChoices({});
          onChanged();
        },
        onError: (error: unknown) => {
          toast.error(errorText(error, "The repair could not be run."));
        },
      }
    );
  }, [repair, repairScope, repairChoices, onChanged]);

  const dialogs = (
    <>
      <FileDetailsDialog
        localView
        open={detailsOpen}
        onOpenChange={setDetailsOpen}
        mediaType={library}
        title={details?.title ?? ""}
        episode={details ? asEpisode(details.entry, flat) : null}
        onEditTracks={
          details
            ? () => {
                setDetailsOpen(false);
                openEditTracks(
                  trackScopeOf(
                    details.title,
                    episodeCode(details.entry.name) || (flat ? "Movie file" : "1 file"),
                    [details.entry]
                  )
                );
              }
            : undefined
        }
      />

      <TrackEditDialog
        key={editKey}
        open={editOpen}
        onOpenChange={setEditOpen}
        mediaType={library}
        scope={editScope}
        jobId={editRunning}
        onJobStarted={setEditJobId}
        reapplyJob={editReapply}
      />

      <RepairDialog
        open={Boolean(repairScope)}
        plan={repairPlan.data ?? null}
        loading={repairPlan.isPending}
        error={
          repairPlan.isError
            ? errorText(repairPlan.error, "Could not check what is out of place here.")
            : null
        }
        submitting={repair.isPending}
        decisions={repairChoices}
        onDecide={(path, choice) =>
          setRepairChoices((current) => {
            const next = { ...current };
            // The rival the preview displayed travels with the choice: the
            // server rebuilds the plan from disk and refuses if that copy has
            // changed, so a decision can never land on a file nobody saw.
            const rival = repairPlan.data?.actions.find((a) => a.relative_path === path)?.rival
              ?.relative_path;
            if (choice && rival) next[path] = { choice, rival };
            else delete next[path];
            return next;
          })
        }
        onOpenChange={(open) => {
          if (open) return;
          setRepairScope(null);
          setRepairChoices({});
        }}
        onConfirm={confirmRepair}
      />
    </>
  );

  return {
    openDetails,
    openEditTracks,
    /** Open the repair review for a title, or one of its season folders. */
    openRepair: (folder: string, season: string | null) => setRepairScope({ folder, season }),
    /** A pop-up of these tools is open: the page's own keys stand down. */
    busy: detailsOpen || editOpen || Boolean(repairScope),
    dialogs,
  };
}
