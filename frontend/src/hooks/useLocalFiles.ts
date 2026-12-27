import { useEffect } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import api from "@/lib/api";
import { useSocket } from "@/hooks/useSocket";
import type {
  FileFacts,
  FileJob,
  FileLibrary,
  FileListing,
  FileRequest,
  UploadedFile,
  UploadReview,
  UploadTypes,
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

/**
 * One picture from a library folder, as the file itself. Asked for with the
 * sign-in the rest of the API uses, which an image address on its own could
 * not carry. Kept in the folders' key family, so a change on the disk
 * refreshes a picture that is open.
 */
export function useLocalPicture(library: FileLibrary, path: string | null) {
  return useQuery({
    queryKey: ["local-files", "picture", library, path],
    queryFn: async ({ signal }) => {
      try {
        const response = await api.get<Blob>("/file-manager/picture", {
          params: { library, path },
          responseType: "blob",
          signal,
        });
        return response.data;
      } catch (error) {
        if (axios.isCancel(error)) throw error;
        // A refusal arrives as a file too. Read the sentence out of it.
        const data = (error as { response?: { data?: unknown } })?.response?.data;
        const said =
          data instanceof Blob
            ? await data
                .text()
                .then((text) => JSON.parse(text) as { message?: string })
                .catch(() => null)
            : null;
        throw new Error(said?.message || "That picture could not be read.", { cause: error });
      }
    },
    enabled: path !== null,
    staleTime: 60000,
    gcTime: 60000,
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
  const socket = useSocket();
  useEffect(() => {
    if (!socket || !jobId) return;
    const update = (job: FileJob) => {
      if (job?.job_id === jobId) queryClient.setQueryData(["local-files-job", jobId], job);
    };
    socket.on("local_files_job", update);
    return () => {
      socket.off("local_files_job", update);
    };
  }, [jobId, queryClient, socket]);

  return useQuery({
    queryKey: ["local-files-job", jobId],
    queryFn: async () => (await api.get<{ job: FileJob }>(`/file-manager/jobs/${jobId}`)).data.job,
    enabled: !!jobId,
    initialData: initial,
    refetchInterval: (query) => (query.state.data?.status === "running" ? 2000 : false),
  });
}

/** Which kinds of file may be uploaded. The list is the server's, not the page's. */
export function useUploadTypes(enabled = true) {
  return useQuery({
    queryKey: ["local-files-upload-types"],
    queryFn: async () => (await api.get<UploadTypes>("/file-manager/upload/types")).data,
    enabled,
    staleTime: Infinity,
    retry: false,
  });
}

export interface UploadChoice {
  key: string;
  name: string;
  size: number;
  /** The first bytes of the file, base64. */
  head: string | null;
}

/** Have the chosen files checked. Sends their names, sizes and first bytes only. */
export async function reviewUpload(
  library: FileLibrary,
  path: string,
  files: UploadChoice[],
  signal?: AbortSignal
): Promise<UploadReview> {
  const body = { library, path, files };
  return (await api.post<{ review: UploadReview }>("/file-manager/upload/review", body, { signal }))
    .data.review;
}

/** Send one file. The request's body is the file itself. */
export async function sendUpload(
  library: FileLibrary,
  path: string,
  name: string,
  file: File,
  onSent: (bytes: number) => void,
  signal: AbortSignal
): Promise<UploadedFile> {
  const response = await api.put<{ file: UploadedFile }>("/file-manager/upload", file, {
    params: { library, path, name },
    headers: { "Content-Type": "application/octet-stream" },
    signal,
    onUploadProgress: (event) => onSent(event.loaded),
  });
  return response.data.file;
}
