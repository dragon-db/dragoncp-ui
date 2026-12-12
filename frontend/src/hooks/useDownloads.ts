import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import { getSocket } from "@/services/socket";
import type { DownloadsOverview, DownloadsReview } from "@/lib/downloads-types";
import type { SpaceJob } from "@/lib/remote-space-types";

/**
 * Every download on the remote server, with what DragonCP makes of each. The
 * server asks the two clients and keeps the answer for two minutes; the
 * remote folders themselves are measured in the background.
 */
export function useDownloads(enabled = true) {
  const queryClient = useQueryClient();
  useEffect(() => {
    const socket = getSocket();
    if (!socket || !enabled) return;
    const update = () => queryClient.invalidateQueries({ queryKey: ["downloads"] });
    socket.on("downloads_changed", update);
    return () => {
      socket.off("downloads_changed", update);
    };
  }, [enabled, queryClient]);

  return useQuery({
    queryKey: ["downloads"],
    queryFn: async () => (await api.get<DownloadsOverview>("/downloads")).data,
    staleTime: 60000,
    enabled,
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
