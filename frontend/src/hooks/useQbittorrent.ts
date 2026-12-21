import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import type {
  QbitAction,
  QbitDone,
  QbitTorrentDetails,
  QbitTorrents,
} from "@/lib/qbittorrent-types";

/**
 * qBittorrent, through DragonCP. The whole list comes in one answer and is
 * searched, filtered and paged here. It is asked again every ten seconds
 * while anything is moving and the tab is in front, and twice a minute while
 * it is quiet. The server answers every open page from one read.
 */
export function useQbitTorrents(enabled = true) {
  return useQuery({
    queryKey: ["qbittorrent", "torrents"],
    queryFn: async () => (await api.get<QbitTorrents>("/qbittorrent/torrents")).data,
    enabled,
    staleTime: 4_000,
    refetchInterval: (query) => {
      const data = query.state.data;
      if (!data || data.state !== "ok") return 30_000;
      const moving =
        (data.totals?.down_speed ?? 0) > 0 ||
        (data.totals?.up_speed ?? 0) > 0 ||
        (data.torrents ?? []).some(
          (row) => row.status === "downloading" || row.status === "checking"
        );
      return moving ? 10_000 : 30_000;
    },
    refetchIntervalInBackground: false,
  });
}

/** Ask qBittorrent now, not from the read of a few seconds ago. */
export function useQbitRefresh() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      (await api.get<QbitTorrents>("/qbittorrent/torrents", { params: { fresh: 1 } })).data,
    onSuccess: (data) => queryClient.setQueryData(["qbittorrent", "torrents"], data),
  });
}

const torrentKey = (hash: string | null) => ["qbittorrent", "torrent", hash];

/** qBittorrent no longer lists the torrent: asking again gets the same answer. */
function isGone(error: unknown): boolean {
  return (error as { response?: { status?: number } } | null)?.response?.status === 404;
}

/** One torrent with its tracker list, while its pop-up is open. */
export function useQbitTorrent(hash: string | null) {
  return useQuery({
    queryKey: torrentKey(hash),
    queryFn: async () => (await api.get<QbitTorrentDetails>(`/qbittorrent/torrents/${hash}`)).data,
    enabled: Boolean(hash),
    staleTime: 4_000,
    refetchInterval: (query) => (isGone(query.state.error) ? false : 10_000),
    refetchIntervalInBackground: false,
    retry: false,
  });
}

function useQbitChange<T>(
  send: (vars: T) => Promise<QbitDone>,
  /** The torrent this change removes from qBittorrent, when it removes one. */
  removes?: (vars: T) => string
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: send,
    onSuccess: (done, vars) => {
      // A rehearsal changed nothing, so there is nothing new to read.
      if (done.rehearsal) return;
      if (removes) {
        // Its own read goes first: asked again, it would only answer "not found".
        const queryKey = torrentKey(removes(vars));
        queryClient.cancelQueries({ queryKey });
        queryClient.removeQueries({ queryKey });
      }
      queryClient.invalidateQueries({ queryKey: ["qbittorrent"] });
      queryClient.invalidateQueries({ queryKey: ["downloads"] });
    },
  });
}

/** Stop, start, force-start or reannounce one torrent. No file is touched. */
export function useQbitAct() {
  return useQbitChange(
    async ({ hash, action }: { hash: string; action: QbitAction }) =>
      (await api.post<QbitDone>(`/qbittorrent/torrents/${hash}/${action}`)).data
  );
}

/** Remove one torrent. The server checks the password and every rule first. */
export function useQbitDelete() {
  return useQbitChange(
    async ({ hash, ...body }: { hash: string; with_files: boolean; password: string }) =>
      (await api.post<QbitDone>(`/qbittorrent/torrents/${hash}/delete`, body)).data,
    ({ hash }) => hash
  );
}
