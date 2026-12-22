import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import api from "@/lib/api";
import type {
  FileDetail,
  FileEvent,
  FileIndexStatus,
  FileList,
  FileListParams,
  FileRow,
  FilesOverview,
  FixRequest,
} from "@/lib/media-file-types";

/**
 * The master media table. Reading it never walks the disk; the index runs in
 * the background, so the overview is polled while it runs.
 */

const KEY = ["media-files"];

export function useFilesOverview() {
  return useQuery({
    queryKey: [...KEY, "overview"],
    queryFn: async () => (await api.get<FilesOverview>("/media-files")).data,
    refetchInterval: (query) => (query.state.data?.index.running ? 2000 : false),
    refetchOnWindowFocus: false,
    retry: false,
  });
}

/** Start the index (first fill, or a check once filled), or stop it. */
export function useFileIndex() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (action: "start" | "stop") =>
      action === "start"
        ? (await api.post<{ started: boolean; index: FileIndexStatus }>("/media-files/index")).data
        : {
            started: false,
            ...(await api.delete<{ stopping: boolean }>("/media-files/index")).data,
          },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [...KEY, "overview"] }),
  });
}

/** Record one kind of check finding in one library (in the background). */
export function useFileFix() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (job: FixRequest) =>
      (await api.post<{ started: boolean; index: FileIndexStatus }>("/media-files/fix", job)).data,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [...KEY, "overview"] }),
  });
}

/**
 * One page of every file. Polled while the index runs, so the first fill
 * shows up as it goes. Keyed on when the last run finished, so a run too
 * quick to be seen running still refreshes the list.
 */
export function useFileList(params: FileListParams, overview: FilesOverview | undefined) {
  const finished = overview?.index.finished_at ?? overview?.last_run?.finished_at ?? null;
  return useQuery({
    queryKey: [...KEY, "list", params, finished],
    queryFn: async () => (await api.get<FileList>("/media-files/list", { params })).data,
    placeholderData: keepPreviousData,
    refetchInterval: overview?.index.running ? 3000 : false,
    refetchOnWindowFocus: false,
    retry: false,
  });
}

/** How many files "Show more" adds. The backend sends at most 200 at once. */
export const FILE_PAGE = 100;

/** The file list as pages that "Show more" adds to, keyed and polled like `useFileList`. */
export function useFilePages(
  params: Omit<FileListParams, "limit" | "offset">,
  overview: FilesOverview | undefined
) {
  const finished = overview?.index.finished_at ?? overview?.last_run?.finished_at ?? null;
  return useInfiniteQuery({
    queryKey: [...KEY, "pages", params, finished],
    queryFn: async ({ pageParam }) =>
      (
        await api.get<FileList>("/media-files/list", {
          params: { ...params, limit: FILE_PAGE, offset: pageParam },
        })
      ).data,
    initialPageParam: 0,
    getNextPageParam: (last) => {
      const next = last.offset + last.files.length;
      return last.files.length > 0 && next < last.total ? next : undefined;
    },
    placeholderData: keepPreviousData,
    refetchInterval: overview?.index.running ? 3000 : false,
    refetchOnWindowFocus: false,
    retry: false,
  });
}

/** One file's row, its title and its history. */
/** One file's history, by where the file is. `file` is null when nothing is recorded yet. */
export function useFileHistory(library: string, path: string | null, enabled: boolean) {
  return useQuery({
    queryKey: [...KEY, "by-path", library, path],
    queryFn: async () =>
      (
        await api.get<{ file: FileRow | null; events: FileEvent[] }>("/media-files/by-path", {
          params: { library, path },
        })
      ).data,
    enabled: enabled && Boolean(path),
    staleTime: 10_000,
    retry: false,
  });
}

/** One edited file a sync replaced, and the edit it lost. */
export interface ReplacedEdit {
  media_type: string;
  rel_path: string;
  name: string;
  old_name: string;
  folder: string;
  in_backups: boolean;
  edited_at: string | null;
  edited_by: string | null;
  edit_summary: string | null;
  edit_job_id: string | null;
}

/** The edited files one sync replaced: what the alert's Re-apply link opens. */
export function useReplacedEdits(transferId: string | null) {
  return useQuery({
    queryKey: [...KEY, "replaced-edits", transferId],
    queryFn: async () =>
      (
        await api.get<{ files: ReplacedEdit[] }>("/media-files/replaced-edits", {
          params: { transfer: transferId },
        })
      ).data.files,
    enabled: Boolean(transferId),
    staleTime: 60_000,
    retry: false,
  });
}

export function useFileDetail(fileId: number | null) {
  return useQuery({
    queryKey: [...KEY, "file", fileId],
    queryFn: async () => (await api.get<FileDetail>(`/media-files/${fileId}`)).data,
    enabled: fileId !== null,
    retry: false,
  });
}
