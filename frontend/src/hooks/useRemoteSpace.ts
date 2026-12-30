import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import { useSocket } from "@/hooks/useSocket";
import type { SpaceJob, SpaceOverview, SpaceReview } from "@/lib/remote-space-types";

/**
 * Every season and film on the remote server, with what DragonCP suggests.
 * The server asks Sonarr and Radarr and keeps the answer for two minutes;
 * nothing here reaches the remote server over SSH.
 */
export function useRemoteSpace() {
  return useQuery({
    queryKey: ["remote-space"],
    queryFn: async () => (await api.get<SpaceOverview>("/remote-space")).data,
    staleTime: 60000,
  });
}

/** Ask Sonarr and Radarr again now. */
export function useRemoteSpaceRefresh() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      (await api.get<SpaceOverview>("/remote-space", { params: { refresh: 1 } })).data,
    onSuccess: (data) => queryClient.setQueryData(["remote-space"], data),
  });
}

/** One read of the remote server: how much of each folder a download still holds. */
export function useSeedingRead() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      (await api.post<{ files: number; seeding_bytes: number }>("/remote-space/seeding")).data,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["remote-space"] }),
  });
}

/** Check what was ticked again, file by file. Deletes nothing. */
export function useSpaceReview() {
  return useMutation({
    mutationFn: async (items: string[]) =>
      (await api.post<SpaceReview>("/remote-space/review", { items })).data,
  });
}

/**
 * Give one season's TBA episodes the titles Sonarr has, before deleting it:
 * the files on the media server and Sonarr's own copies. Deletes nothing.
 */
export function useSpaceRename() {
  return useMutation({
    mutationFn: async (item: string) =>
      (
        await api.post<{ renamed: number; failed: number; rehearsal: boolean; message: string }>(
          "/remote-space/rename",
          { item }
        )
      ).data,
  });
}

/** Start the delete. The server checks the password before anything else. */
export function useSpaceDelete() {
  return useMutation({
    mutationFn: async (body: {
      items: string[];
      typed: Record<string, string>;
      /** Each item's `seen` from the review the admin is looking at. */
      seen: Record<string, string>;
      /** Per item, the downloads the review offered and the admin left switched on. */
      downloads?: Record<string, string[]>;
      password: string;
    }) => (await api.post<{ job: SpaceJob }>("/remote-space/delete", body)).data.job,
  });
}

/**
 * One run, live. The server pushes each step; the slow poll is only for a
 * socket that dropped, and stops once the run is over.
 */
export function useSpaceJob(jobId: string | null, initial?: SpaceJob) {
  const queryClient = useQueryClient();
  const socket = useSocket();
  useEffect(() => {
    if (!socket || !jobId) return;
    const update = (job: SpaceJob) => {
      if (job?.job_id === jobId) queryClient.setQueryData(["remote-space-job", jobId], job);
    };
    socket.on("remote_space_job", update);
    return () => {
      socket.off("remote_space_job", update);
    };
  }, [jobId, queryClient, socket]);

  return useQuery({
    queryKey: ["remote-space-job", jobId],
    queryFn: async () => (await api.get<{ job: SpaceJob }>(`/remote-space/jobs/${jobId}`)).data.job,
    enabled: !!jobId,
    initialData: initial,
    refetchInterval: (query) => (query.state.data?.status === "running" ? 3000 : false),
  });
}
