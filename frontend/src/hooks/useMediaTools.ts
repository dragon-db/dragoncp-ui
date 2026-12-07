import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import type {
  EditJob,
  EditOverrides,
  EditPreview,
  EditRecipe,
  MediaProbe,
  MediaToolsSide,
  MediaToolsSideStatus,
  MediaToolsStatus,
} from "@/lib/media-tools-types";

/**
 * Which media tools each server has, and whether they read the library.
 *
 * Reading the status runs nothing, so it is cheap; a check runs the tools (and
 * on the remote server, a few commands over the browse session), so it happens
 * only when asked, or once on its own when nothing has been checked yet.
 */

const KEY = ["media-tools"];

export function useMediaTools() {
  return useQuery({
    queryKey: KEY,
    queryFn: async () => {
      const response = await api.get<MediaToolsStatus & { success: boolean }>("/media-tools");
      return { local: response.data.local, remote: response.data.remote };
    },
    refetchOnWindowFocus: false,
    staleTime: 60_000,
    retry: false,
  });
}

export function useMediaToolsCheck() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ side, auto = false }: { side: MediaToolsSide; auto?: boolean }) => {
      const response = await api.post<{ success: boolean; result: MediaToolsSideStatus }>(
        "/media-tools/check",
        { side, auto }
      );
      return response.data.result;
    },
    onSuccess: (result) => {
      queryClient.setQueryData<MediaToolsStatus>(KEY, (old) =>
        old ? { ...old, [result.side]: result } : old
      );
    },
  });
}

/**
 * What one file holds, read on one server.
 *
 * Keyed on the file's size and modified time as well as its path: the same
 * file is read once however often its details are opened, and a file that
 * has been replaced is read again. Never retried by itself — on the remote
 * server a retry is a person's decision.
 */
export function useFileDetails(
  side: MediaToolsSide,
  library: string,
  path: string | null,
  stamp: { size: number | null; mtime: number | null },
  enabled: boolean
) {
  return useQuery({
    queryKey: [...KEY, "probe", side, library, path, stamp.size, stamp.mtime],
    queryFn: async () => {
      const response = await api.post<MediaProbe & { success: boolean }>("/media-tools/probe", {
        side,
        library,
        path,
      });
      return response.data;
    },
    enabled: enabled && Boolean(path),
    staleTime: Infinity,
    gcTime: 30 * 60_000,
    retry: false,
    refetchOnWindowFocus: false,
  });
}

// ------------------------------------------------------------------ track edits

export interface EditRequest {
  library: string;
  paths: string[];
  recipe: EditRecipe;
  overrides: EditOverrides;
}

/**
 * What a track edit would do, file by file. Reads the files on the media
 * server (header only, cached there by size and time), so a change to the
 * recipe answers in a moment; the last answer stays on screen meanwhile.
 */
export function useEditPreview(request: EditRequest | null) {
  return useQuery({
    queryKey: [...KEY, "edit-preview", request],
    queryFn: async () => {
      const response = await api.post<EditPreview & { success: boolean }>(
        "/media-tools/edits/preview",
        request
      );
      return response.data;
    },
    enabled: request !== null && request.paths.length > 0,
    placeholderData: keepPreviousData,
    staleTime: 15_000,
    retry: false,
    refetchOnWindowFocus: false,
  });
}

export function useApplyEdit() {
  return useMutation({
    mutationFn: async (
      body: EditRequest & { stamps: Record<string, { size: number | null; mtime: number | null }> }
    ) => {
      const response = await api.post<{ success: boolean; job: EditJob }>(
        "/media-tools/edits",
        body
      );
      return response.data.job;
    },
  });
}

export function useUndoEdit() {
  return useMutation({
    mutationFn: async (jobId: string) => {
      const response = await api.post<{ success: boolean; job: EditJob }>(
        `/media-tools/edits/${jobId}/undo`
      );
      return response.data.job;
    },
  });
}

/** A running job, every 0.8 s until it ends. */
export function useEditJob(jobId: string | null) {
  return useQuery({
    queryKey: [...KEY, "edit-job", jobId],
    queryFn: async () => {
      const response = await api.get<{ success: boolean; job: EditJob }>(
        `/media-tools/edits/${jobId}`
      );
      return response.data.job;
    },
    enabled: Boolean(jobId),
    refetchInterval: (query) => (query.state.data?.status === "running" ? 800 : false),
    refetchIntervalInBackground: true,
    retry: 2,
  });
}

/** The last few edits of one title, newest first: Undo after a reload. */
export function useEditHistory(library: string, folder: string | null, enabled: boolean) {
  return useQuery({
    queryKey: [...KEY, "edit-history", library, folder],
    queryFn: async () => {
      const response = await api.get<{ success: boolean; jobs: EditJob[] }>("/media-tools/edits", {
        params: { library, folder },
      });
      return response.data.jobs;
    },
    enabled: enabled && Boolean(folder),
    staleTime: 10_000,
    retry: false,
  });
}
