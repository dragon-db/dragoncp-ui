import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import { useSocket } from "@/hooks/useSocket";
import type { DownloadDetails, DownloadsOverview, DownloadsReview } from "@/lib/downloads-types";
import type { SpaceJob } from "@/lib/remote-space-types";

/**
 * Every download on the remote server, with what DragonCP makes of each. The
 * server asks the two clients and keeps the answer for two minutes; the
 * remote folders themselves are measured in the background.
 */
export function useDownloads(enabled = true) {
  const queryClient = useQueryClient();
  const socket = useSocket();
  useEffect(() => {
    if (!socket || !enabled) return;
    const update = () => queryClient.invalidateQueries({ queryKey: ["downloads"] });
    socket.on("downloads_changed", update);
    return () => {
      socket.off("downloads_changed", update);
    };
  }, [enabled, queryClient, socket]);

  return useQuery({
    queryKey: ["downloads"],
    queryFn: async () => (await api.get<DownloadsOverview>("/downloads")).data,
    staleTime: 60000,
    // The measurement runs in the background, and its event only reaches a page
    // with live updates on.
    refetchInterval: (query) => (query.state.data?.measuring ? 5000 : false),
    enabled,
  });
}

/**
 * One download, opened: how it seeds this moment, how its trackers answer,
 * and the other torrents on the same files. Asked again every ten seconds
 * while the pop-up is open, and never in a background tab.
 *
 * `open` false keeps the last answer and stops asking: a pop-up that is
 * closing still shows what it showed.
 */
export function useDownloadDetails(key: string | null, open = true) {
  return useQuery({
    queryKey: ["downloads", "details", key],
    queryFn: async () =>
      (await api.get<DownloadDetails>("/downloads/details", { params: { key } })).data,
    enabled: Boolean(key) && open,
    staleTime: 5000,
    refetchInterval: (query) => (query.state.data?.kind === "torrent" ? 10000 : false),
    refetchIntervalInBackground: false,
    retry: false,
  });
}

/** Ask the download clients again now. */
export function useDownloadsRefresh() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      (await api.get<DownloadsOverview>("/downloads", { params: { refresh: 1 } })).data,
    onSuccess: (data) => queryClient.setQueryData(["downloads"], data),
  });
}

/** Measure the remote folders now. The server allows one every ten minutes. */
export function useMeasure() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      (await api.post<{ started: boolean; message: string }>("/downloads/measure")).data,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["downloads"] }),
  });
}

/** Read what was ticked again, on the remote server. Removes nothing. */
export function useDownloadsReview() {
  return useMutation({
    mutationFn: async (items: string[]) =>
      (await api.post<DownloadsReview>("/downloads/review", { items })).data,
  });
}

/** Start the remove run. The server checks the password before anything else. */
export function useDownloadsRemove() {
  return useMutation({
    mutationFn: async (body: {
      items: string[];
      /** Each item's `seen` from the review the admin is looking at. */
      seen: Record<string, string>;
      password: string;
    }) => (await api.post<{ job: SpaceJob }>("/downloads/remove", body)).data.job,
  });
}
