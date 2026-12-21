import {
  keepPreviousData,
  useIsMutating,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import api from "@/lib/api";
import { errorText } from "@/lib/api-error";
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

function useSabChange<T>(send: (vars: T) => Promise<SabDone>, mutationKey?: string[]) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey,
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

const ORPHAN_RETRY_KEY = ["sabnzbd", "orphan-retry"];

/** Put an orphaned job back in SABnzbd's queue. */
export function useSabOrphanRetry() {
  return useSabChange(
    async (name: string) => (await api.post<SabDone>("/sabnzbd/orphans/retry", { name })).data,
    ORPHAN_RETRY_KEY
  );
}

/** How many orphaned jobs are on their way back to the queue right now. */
export function useSabOrphanRetrying() {
  return useIsMutating({ mutationKey: ORPHAN_RETRY_KEY });
}

/** The server takes no more than this many orphaned jobs in one call. */
const ORPHANS_PER_CALL = 50;

/** No answer at all, or the password or the sign-in was refused: the next call would fare no better. */
function endsRun(failure: unknown): boolean {
  const status = (failure as { response?: { status?: number } } | null)?.response?.status;
  return status == null || status === 401 || status === 403 || status === 429;
}

/**
 * Have SABnzbd delete orphaned jobs. The server checks the password first.
 * A long list goes in calls of fifty, one after the other, and comes back as
 * one answer that says what went and what did not.
 */
export function useSabOrphanDelete() {
  return useSabChange(async ({ names, password }: { names: string[]; password: string }) => {
    const send = async (batch: string[]) =>
      (await api.post<SabDone>("/sabnzbd/orphans/delete", { names: batch, password })).data;
    if (names.length <= ORPHANS_PER_CALL) return send(names);

    const deleted: string[] = [];
    const failed: { name: string; why: string }[] = [];
    let rehearsed = 0;
    let refusal: unknown;
    for (let at = 0; at < names.length; at += ORPHANS_PER_CALL) {
      const batch = names.slice(at, at + ORPHANS_PER_CALL);
      try {
        const done = await send(batch);
        if (done.rehearsal) rehearsed += batch.length;
        deleted.push(...(done.deleted ?? []));
        failed.push(...(done.failed ?? []));
      } catch (failure) {
        refusal ??= failure;
        const why = errorText(failure, "SABnzbd did not answer.");
        failed.push(...batch.map((name) => ({ name, why })));
        if (endsRun(failure)) {
          const untried = names.slice(at + ORPHANS_PER_CALL);
          failed.push(...untried.map((name) => ({ name, why: "Not tried." })));
          break;
        }
      }
    }
    // Nothing went: the first refusal is the whole answer, as it is for a short list.
    if (refusal && !deleted.length && !rehearsed) throw refusal;
    const missed = failed.length ? ` ${failed.length} could not be deleted.` : "";
    if (rehearsed) {
      return {
        rehearsal: true,
        message: `${rehearsed} orphaned jobs would have been deleted.${missed}`,
        failed,
      };
    }
    return {
      message: failed.length
        ? `Deleted ${deleted.length}.${missed}`
        : `Deleted ${deleted.length} orphaned jobs.`,
      deleted,
      failed,
    };
  });
}

export function useSabClearWarnings() {
  return useSabChange<void>(async () => (await api.post<SabDone>("/sabnzbd/warnings/clear")).data);
}
