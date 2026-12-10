import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import type {
  ExploreBackupRun,
  ExploreDryRun,
  ExploreHistoryRun,
  ExplorePlan,
  ExploreRepairPlan,
  ExploreRepairResult,
  RepairDecision,
  ExploreSeason,
  ExploreSession,
  ExploreTree,
} from "@/lib/explore-types";

/**
 * Explore paints the saved comparison at once, then checks the remote: on
 * opening the page (`useExploreCheck`) and on Re-check (`useExploreRefresh`).
 * The server decides whether a check walks the remote — a walk from the last
 * two minutes answers unless something was imported since — so neither is
 * something to fire on focus or on a timer.
 */
export function useExploreTree(mediaType: string) {
  return useQuery({
    queryKey: ["explore", "tree", mediaType],
    queryFn: async () => {
      const response = await api.get<ExploreTree>(`/explore/tree/${mediaType}`);
      return response.data;
    },
    enabled: !!mediaType,
    staleTime: 60_000,
  });
}

function useTreeCheck(mediaType: string, check: "auto" | "refresh") {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const response = await api.get<ExploreTree>(`/explore/tree/${mediaType}?check=${check}`);
      return response.data;
    },
    onSuccess: (data) => {
      queryClient.setQueryData(["explore", "tree", mediaType], data);
      // The TBA counts come from the file records, not from this read.
      queryClient.invalidateQueries({ queryKey: ["explore", "titles", mediaType], exact: true });
      if (data.walked) {
        queryClient.invalidateQueries({ queryKey: ["explore", "series", mediaType] });
        queryClient.invalidateQueries({ queryKey: ["explore", "season", mediaType] });
      }
      queryClient.invalidateQueries({ queryKey: ["runtime", "status"] });
    },
  });
}

/** Opening the page: brings the comparison up to date, connecting if it may. */
export function useExploreCheck(mediaType: string) {
  return useTreeCheck(mediaType, "auto");
}

/** Re-check: reads the remote again unless a walk finished seconds ago. */
export function useExploreRefresh(mediaType: string) {
  return useTreeCheck(mediaType, "refresh");
}

/** Connect from the Explore page. The server spaces attempts; a refusal says until when. */
export function useExploreConnect() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const response = await api.post<{ ok: boolean; message: string; session: ExploreSession }>(
        "/explore/connect"
      );
      return response.data;
    },
    onSuccess: () => {
      // A season that failed while disconnected loads again.
      queryClient.invalidateQueries({ queryKey: ["explore", "season"] });
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["runtime", "status"] });
    },
  });
}

// There is no hook for GET /explore/series: the tree already carries every
// series' seasons, which is what lets several stay expanded at once. The
// endpoint stays as the middle step of the API and is covered by its tests.

export function useExploreSeason(mediaType: string, folder: string | null, season: string | null) {
  return useQuery({
    queryKey: ["explore", "season", mediaType, folder, season],
    queryFn: async () => {
      const response = await api.get<{ season: ExploreSeason }>(
        `/explore/season/${mediaType}/${encodeURIComponent(folder!)}/${encodeURIComponent(season!)}`
      );
      return response.data.season;
    },
    enabled: !!mediaType && !!folder && !!season,
  });
}

export function useExploreHistory(
  mediaType: string,
  folder: string | null,
  season?: string | null
) {
  return useQuery({
    queryKey: ["explore", "history", mediaType, folder, season ?? null],
    queryFn: async () => {
      const response = await api.get<{ runs: ExploreHistoryRun[] }>(
        `/explore/history/${mediaType}/${encodeURIComponent(folder!)}`,
        { params: season ? { season } : undefined }
      );
      return response.data.runs;
    },
    enabled: !!mediaType && !!folder,
  });
}

/**
 * What repairing the stranded files in this scope would do. Moves nothing.
 *
 * Only asked for once the comparison has already said there are some, so it is
 * enabled by the caller rather than run alongside every season view.
 */
export function useExploreRepairPlan(
  mediaType: string,
  folder: string | null,
  season?: string | null
) {
  return useQuery({
    queryKey: ["explore", "repair", mediaType, folder, season ?? null],
    queryFn: async () => {
      const response = await api.get<{ plan: ExploreRepairPlan }>(
        `/explore/repair/${mediaType}/${encodeURIComponent(folder!)}`,
        { params: season ? { season } : undefined }
      );
      return response.data.plan;
    },
    enabled: !!mediaType && !!folder,
  });
}

/**
 * Move the stranded files back where they belong.
 *
 * The request carries the scope only — the server rebuilds the plan from the
 * disk as it is now, so nothing here can name a file to move.
 */
export function useExploreRepair(mediaType: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      folder,
      season,
      decisions,
    }: {
      folder: string;
      season?: string | null;
      /** Only for files whose place is already taken, keyed by their path. */
      decisions?: Record<string, RepairDecision>;
    }) => {
      const response = await api.post<{ status: string } & ExploreRepairResult>(
        `/explore/repair/${mediaType}/${encodeURIComponent(folder)}`,
        { ...(season ? { season } : {}), ...(decisions ? { decisions } : {}) }
      );
      return response.data;
    },
    onSuccess: () => {
      // The comparison counted those files as misplaced, so everything derived
      // from it is now wrong until it re-reads.
      queryClient.invalidateQueries({ queryKey: ["explore"] });
    },
  });
}

/**
 * Copies moved aside by an earlier sync for this series, or one of its seasons.
 *
 * Restoring one goes through the Backups endpoints, which own matching the
 * saved copy back to a destination file and confirming the replacement.
 */
export function useExploreBackups(
  mediaType: string,
  folder: string | null,
  season?: string | null
) {
  return useQuery({
    queryKey: ["explore", "backups", mediaType, folder, season ?? null],
    queryFn: async () => {
      const response = await api.get<{ backups: ExploreBackupRun[] }>(
        `/explore/backups/${mediaType}/${encodeURIComponent(folder!)}`,
        { params: season ? { season } : undefined }
      );
      return response.data.backups;
    },
    enabled: !!mediaType && !!folder,
  });
}

export interface PlanRequest {
  media_type: string;
  operation: "sync_series" | "sync_season" | "sync_seasons" | "download" | "replace";
  folder: string;
  season?: string | null;
  /** Several ticked seasons, brought up to date as one plan. */
  seasons?: string[];
  codes?: string[];
}

/**
 * Ask the server what an operation would do. The server computes and stores the
 * plan and hands back its id; the client never describes the work itself.
 */
export function useExplorePlan() {
  return useMutation({
    mutationFn: async (request: PlanRequest) => {
      const response = await api.post<{ plan: ExplorePlan }>("/explore/plan", request);
      return response.data.plan;
    },
  });
}

/**
 * Rehearse a plan: rsync is asked what it would do, with `--dry-run`, and its
 * answer is reported back. Nothing is moved and the plan stays runnable, so
 * this can be done as many times as you like before deciding.
 */
export function useExploreDryRun() {
  return useMutation({
    mutationFn: async (planId: string) => {
      const response = await api.post<ExploreDryRun>("/explore/dry-run", { plan_id: planId });
      return response.data;
    },
  });
}

/** Execute a plan by id. Anything that failed its checks needs the typed name. */
export function useExploreExecute(mediaType: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: { plan_id: string; override?: boolean; confirm_text?: string }) => {
      // A series plan becomes one transfer per season, so this comes back
      // plural. `transfer_id` is still set when there is exactly one.
      const response = await api.post<{
        message: string;
        transfer_id: string | null;
        transfer_ids: string[];
        runs: Array<{ season_label: string; transfer_id: string; state: string }>;
      }>("/explore/transfer", body);
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["transfers"] });
      queryClient.invalidateQueries({ queryKey: ["explore", "history"] });
      // A run that replaces or removes anything creates a backup, so the
      // panel listing them is stale the moment one starts.
      queryClient.invalidateQueries({ queryKey: ["explore", "backups"] });
      queryClient.invalidateQueries({ queryKey: ["explore", "tree", mediaType] });
    },
  });
}

export interface ExploreLibrary {
  id: string;
  label: string;
  remote_path: string;
  local_path: string;
  configured: boolean;
  local_exists: boolean;
  checked_at: string | null;
}

/** The configured libraries — used by the switcher and the remote path readout. */
export function useExploreLibraries() {
  return useQuery({
    queryKey: ["explore", "libraries"],
    queryFn: async () => {
      const response = await api.get<{ libraries: ExploreLibrary[] }>("/explore/libraries");
      return response.data.libraries;
    },
    staleTime: 5 * 60_000,
  });
}
