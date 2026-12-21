import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import type { SabDone, SabHistory, SabLive, SabProblems } from "@/lib/sabnzbd-types";

/**
 * SABnzbd, through DragonCP. The queue is asked again every few seconds while
 * something is arriving and the tab is in front, and four times a minute while
 * it is idle. The server answers every open page from one read.
 */
export function useSabLive(enabled = true) {
  return useQuery({
    queryKey: ["sabnzbd", "live"],
    queryFn: async () => (await api.get<SabLive>("/sabnzbd/live")).data,
    enabled,
    staleTime: 2_000,
    refetchInterval: (query) => {
      const data = query.state.data;
      if (!data || data.state !== "ok") return 30_000;
      const busy = (data.jobs?.length ?? 0) > 0 || (data.working?.length ?? 0) > 0;
      return busy && !data.paused ? 4_000 : 15_000;
    },
    refetchIntervalInBackground: false,
  });
}

export interface SabHistoryQuery {
  start: number;
  limit: number;
  search: string;
  failed: boolean;
}

export function useSabHistory(query: SabHistoryQuery, enabled = true) {
  return useQuery({
    queryKey: ["sabnzbd", "history", query],
    queryFn: async () =>
      (
        await api.get<SabHistory>("/sabnzbd/history", {
          params: {
            start: query.start,
            limit: query.limit,
            search: query.search || undefined,
            failed: query.failed ? 1 : undefined,
          },
        })
      ).data,
    enabled,
    staleTime: 20_000,
    placeholderData: keepPreviousData,
  });
}

/** Orphaned jobs and warnings. Also what the Problems tab's count is made of. */
export function useSabProblems(enabled = true) {
  return useQuery({
    queryKey: ["sabnzbd", "problems"],
    queryFn: async () => (await api.get<SabProblems>("/sabnzbd/problems")).data,
    enabled,
    staleTime: 30_000,
    refetchInterval: 120_000,
    refetchIntervalInBackground: false,
  });
}

export function useSabProblemsRefresh() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      (await api.get<SabProblems>("/sabnzbd/problems", { params: { fresh: 1 } })).data,
    onSuccess: (data) => queryClient.setQueryData(["sabnzbd", "problems"], data),
  });
}

function useSabChange<T>(send: (vars: T) => Promise<SabDone>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: send,
    onSuccess: (done) => {
      // A rehearsal changed nothing, so there is nothing new to read.
      if (done.rehearsal) return;
      queryClient.invalidateQueries({ queryKey: ["sabnzbd"] });
      queryClient.invalidateQueries({ queryKey: ["downloads"] });
    },
  });
}

/** Ask SABnzbd to try a failed job again. */
export function useSabRetry() {
  return useSabChange(
    async (jobId: string) =>
      (await api.post<SabDone>(`/sabnzbd/history/${encodeURIComponent(jobId)}/retry`)).data
  );
}

/** Take a job off SABnzbd's history. Its files are not touched. */
export function useSabForget() {
  return useSabChange(
    async (jobId: string) =>
      (await api.post<SabDone>(`/sabnzbd/history/${encodeURIComponent(jobId)}/forget`)).data
  );
}

/** Put an orphaned job back in SABnzbd's queue. */
export function useSabOrphanRetry() {
  return useSabChange(
    async (name: string) => (await api.post<SabDone>("/sabnzbd/orphans/retry", { name })).data
  );
}

/** Have SABnzbd delete orphaned jobs. The server checks the password first. */
export function useSabOrphanDelete() {
  return useSabChange(
    async (body: { names: string[]; password: string }) =>
      (await api.post<SabDone>("/sabnzbd/orphans/delete", body)).data
  );
}

export function useSabClearWarnings() {
  return useSabChange<void>(async () => (await api.post<SabDone>("/sabnzbd/warnings/clear")).data);
}
