import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import { useSocket } from "@/hooks/useSocket";
import type { StorageOverview } from "@/lib/storage-types";

/**
 * How full every disk is. The server reads the disks every 15 minutes and
 * keeps the figures; this only ever reads what it kept, so opening the
 * dashboard never reaches a disk or the remote server.
 */
export function useStorage() {
  const queryClient = useQueryClient();
  const socket = useSocket();
  useEffect(() => {
    if (!socket) return;
    const refresh = () => queryClient.invalidateQueries({ queryKey: ["storage"] });
    socket.on("storage_changed", refresh);
    return () => {
      socket.off("storage_changed", refresh);
    };
  }, [queryClient, socket]);

  return useQuery({
    queryKey: ["storage"],
    queryFn: async () => (await api.get<StorageOverview>("/storage")).data,
    refetchInterval: 60000,
  });
}

/** Read every disk now. The server refuses a second within a minute. */
export function useStorageCheck() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      (await api.post<{ success: boolean; message: string }>("/storage/check")).data,
    onSuccess: () => {
      // The check takes a few seconds; the socket says when it is done.
      window.setTimeout(() => queryClient.invalidateQueries({ queryKey: ["storage"] }), 4000);
    },
  });
}

/** Restart the remote server's disk API, over SSH. */
export function useRestartDiskApi() {
  return useMutation({
    mutationFn: async () =>
      (await api.post<{ success: boolean; message: string }>("/storage/disk-api/restart")).data,
  });
}
