import { useEffect } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import { getSocket } from "@/services/socket";
import type {
  FileFacts,
  FileJob,
  FileLibrary,
  FileListing,
  FileRequest,
} from "@/lib/local-files-types";

/**
 * What is in one folder of one library on the media server. Reads that folder
 * and nothing below it, and never asks the remote server anything.
 */
export function useLocalFiles(library: FileLibrary, path: string, enabled = true) {
  return useQuery({
    queryKey: ["local-files", library, path],
    queryFn: async () =>
      (await api.get<FileListing>("/file-manager", { params: { library, path } })).data,
    enabled,
    staleTime: 15000,
    placeholderData: keepPreviousData,
    retry: false,
  });
}

/**
 * Per title: whether the remote server has it (from the saved comparison, not
 * from a login) and how many of its files sit in a nested folder. Kept under
 * the same key family as the folders, so anything that changes the disk
 * refreshes it too.
 */
export function useLocalFacts(library: FileLibrary) {
  return useQuery({
    queryKey: ["local-files", "facts", library],
    queryFn: async () =>
      (await api.get<FileFacts>("/file-manager/facts", { params: { library } })).data,
    staleTime: 60000,
    placeholderData: keepPreviousData,
    retry: false,
  });
}

/** Start the run that was reviewed. A delete sends the password too. */
export function useFilesRun() {
  return useMutation({
    mutationFn: async (body: FileRequest & { seen: string; typed?: string; password?: string }) =>
      (await api.post<{ job: FileJob }>("/file-manager/run", body)).data.job,
  });
}

/** Stop a run after the file it is on. What is done stays done. */
export function useFilesStop() {
  return useMutation({
    mutationFn: async (jobId: string) =>
      (await api.post<{ job: FileJob }>(`/file-manager/jobs/${jobId}/stop`)).data.job,
  });
}

/**
 * One run, live. The server pushes each step; the slow poll is only for a
 * socket that dropped, and stops once the run is over.
 */
export function useFilesJob(jobId: string | null, initial?: FileJob) {
  const queryClient = useQueryClient();
  useEffect(() => {
    const socket = getSocket();
    if (!socket || !jobId) return;
    const update = (job: FileJob) => {
      if (job?.job_id === jobId) queryClient.setQueryData(["local-files-job", jobId], job);
    };
    socket.on("local_files_job", update);
    return () => {
      socket.off("local_files_job", update);
    };
  }, [jobId, queryClient]);

  return useQuery({
    queryKey: ["local-files-job", jobId],
    queryFn: async () => (await api.get<{ job: FileJob }>(`/file-manager/jobs/${jobId}`)).data.job,
    enabled: !!jobId,
    initialData: initial,
    refetchInterval: (query) => (query.state.data?.status === "running" ? 2000 : false),
  });
}
