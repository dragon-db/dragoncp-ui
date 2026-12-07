import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import api from "@/lib/api";
import type { FileLibrary } from "@/lib/media-file-types";
import type {
  MediaTitle,
  TitleList,
  TitleListItem,
  TitleListParams,
  TitlePick,
  TitleScan,
  TitlesOverview,
  TmdbCandidates,
} from "@/lib/media-title-types";

/**
 * The title table. Reading it is cheap (no disk walk, no TMDB call); the scan
 * runs in the background, so the overview is polled while it runs.
 */

const KEY = ["media-titles"];

export function useTitlesOverview() {
  return useQuery({
    queryKey: [...KEY, "overview"],
    queryFn: async () => (await api.get<TitlesOverview>("/media-titles")).data,
    refetchInterval: (query) => (query.state.data?.scan.running ? 2000 : false),
    refetchOnWindowFocus: false,
    retry: false,
  });
}

/**
 * One page of every title. Polled while a scan runs, so new folders and new
 * TMDB matches appear as they land. Keyed on when the last scan finished, so
 * a scan too quick to be seen running still refreshes the list, and on when
 * the file index last finished (`filesStamp`), which changes the file counts.
 */
export function useTitleList(
  params: TitleListParams,
  scan: TitleScan | undefined,
  filesStamp: string | null = null,
  enabled = true
) {
  return useQuery({
    queryKey: [...KEY, "list", params, scan?.finished_at ?? null, filesStamp],
    queryFn: async () => (await api.get<TitleList>("/media-titles/list", { params })).data,
    placeholderData: keepPreviousData,
    refetchInterval: scan?.running ? 3000 : false,
    refetchOnWindowFocus: false,
    retry: false,
    enabled,
  });
}

/** How many titles "Show more" adds. The backend sends at most 200 at once. */
export const TITLE_PAGE = 100;

/**
 * The title list as pages that "Show more" adds to, keyed and polled like
 * `useTitleList`.
 */
export function useTitlePages(
  params: Omit<TitleListParams, "limit" | "offset">,
  scan: TitleScan | undefined,
  filesStamp: string | null = null
) {
  return useInfiniteQuery({
    queryKey: [...KEY, "pages", params, scan?.finished_at ?? null, filesStamp],
    queryFn: async ({ pageParam }) =>
      (
        await api.get<TitleList>("/media-titles/list", {
          params: { ...params, limit: TITLE_PAGE, offset: pageParam },
        })
      ).data,
    initialPageParam: 0,
    getNextPageParam: (last) => {
      const next = last.offset + last.titles.length;
      return last.titles.length > 0 && next < last.total ? next : undefined;
    },
    placeholderData: keepPreviousData,
    refetchInterval: scan?.running ? 3000 : false,
    refetchOnWindowFocus: false,
    retry: false,
  });
}

/**
 * The title whose folder this is, for a check finding that names only paths.
 * Null when no title has that folder (a folder renamed since the last scan).
 */
export function useTitleAt(library: FileLibrary | null, folder: string | null) {
  return useQuery({
    queryKey: [...KEY, "at", library, folder],
    queryFn: async (): Promise<TitleListItem | null> => {
      const page = (
        await api.get<TitleList>("/media-titles/list", {
          params: { q: folder, library, limit: 20, offset: 0 },
        })
      ).data;
      return page.titles.find((title) => title.folder === folder) ?? null;
    },
    enabled: Boolean(library && folder),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  });
}

export function useUnmatchedTitles(enabled: boolean) {
  return useQuery({
    queryKey: [...KEY, "unmatched"],
    queryFn: async () =>
      (await api.get<{ titles: MediaTitle[] }>("/media-titles/unmatched")).data.titles,
    enabled,
    refetchOnWindowFocus: false,
    retry: false,
  });
}

export function useTitleScan() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      (await api.post<{ started: boolean; scan: TitleScan }>("/media-titles/scan")).data,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [...KEY, "overview"] }),
  });
}

export function useTmdbCandidates(titleId: number | null, query: string, enabled: boolean) {
  return useQuery({
    queryKey: [...KEY, "candidates", titleId, query],
    queryFn: async () =>
      (
        await api.get<TmdbCandidates>(`/media-titles/${titleId}/tmdb-search`, {
          params: query ? { q: query } : undefined,
        })
      ).data,
    enabled: enabled && titleId !== null,
    staleTime: 5 * 60_000,
    retry: false,
  });
}

/** Pick a TMDB entry, say there is none, or forget either so the scan looks again. */
export function useTitleTmdb() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      titleId,
      action,
      tmdbId,
    }: {
      titleId: number;
      action: "pick" | "none" | "again";
      tmdbId?: number;
    }) => {
      const url = `/media-titles/${titleId}/tmdb`;
      const response =
        action === "pick"
          ? await api.put<TitlePick>(url, { tmdb_id: tmdbId })
          : await api.delete<TitlePick>(url, {
              params: action === "none" ? { none: 1 } : undefined,
            });
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
}
