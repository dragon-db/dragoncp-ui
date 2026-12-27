import { useEffect, useMemo } from "react";
import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import api, { activityApi } from "@/lib/api";
import { HISTORY_LENS_ACTIONS } from "@/lib/backup-types";
import type {
  AutoDeleteQueue,
  KeepNewestPreview,
  BackupCatalogue,
  BackupCoverage,
  BackupIndex,
  BackupLibrary,
  BackupReview,
  BackupRunDetail,
  BackupRunList,
  BackupsOverview,
  Capture,
  DeletePreview,
  DeleteResult,
  HistoryDetail,
  HistoryLens,
  IndexCheckResult,
  LeftoversResult,
  LinkGroup,
  MediaVersions,
  RebuildResult,
  RestoreAnswer,
  RetentionInput,
  RetentionPreview,
  RetentionRule,
  RetentionRunResult,
  SeasonSummary,
  SlotDetail,
  SlotSort,
  SlotSummary,
  TitleSummary,
  UndoAnswer,
  WatchingStream,
  VersionComparison,
} from "@/lib/backup-types";
import { useSocket } from "@/hooks/useSocket";
import { nowIso } from "@/lib/time";

/**
 * Data for the Backups page.
 *
 * Everything is keyed under `["backups", ...]` so one invalidation after a
 * restore, a delete or a rebuild refreshes the whole screen — these views are
 * all projections of the same tree, and letting them drift apart is how a page
 * ends up showing a version that is no longer on disk.
 */

const KEY = "backups";

export function useBackupsOverview() {
  return useQuery({
    queryKey: [KEY, "overview"],
    queryFn: async () => {
      const response = await api.get<{ status: string } & BackupsOverview>("/backups/overview");
      return response.data;
    },
  });
}

/** With `pinned`, only the titles that hold a pinned version. */
export function useBackupTitles(library?: BackupLibrary, pinned = false) {
  return useQuery({
    queryKey: [KEY, "titles", library ?? "all", pinned],
    queryFn: async () => {
      const params = new URLSearchParams();
      if (library) params.set("library", library);
      if (pinned) params.set("pinned", "1");
      const response = await api.get<{ status: string; titles: TitleSummary[] }>(
        `/backups/titles?${params}`
      );
      return response.data.titles;
    },
  });
}

export function useBackupSeasons(library?: BackupLibrary, title?: string | null) {
  return useQuery({
    queryKey: [KEY, "seasons", library, title],
    queryFn: async () => {
      const params = new URLSearchParams({ library: library!, title: title! });
      const response = await api.get<{ status: string; seasons: SeasonSummary[] }>(
        `/backups/seasons?${params}`
      );
      return response.data.seasons;
    },
    enabled: Boolean(library && title),
  });
}

export function useBackupSlots(filters: {
  library?: BackupLibrary;
  title?: string | null;
  season?: number | null;
  search?: string;
  limit?: number;
  offset?: number;
  sort?: SlotSort;
  /** Only the movies and episodes that hold a pinned version. */
  pinned?: boolean;
}) {
  const {
    library,
    title,
    season,
    search,
    limit = 200,
    offset = 0,
    sort = "recent",
    pinned = false,
  } = filters;
  return useQuery({
    queryKey: [KEY, "slots", library, title, season, search, limit, offset, sort, pinned],
    queryFn: async () => {
      const params = new URLSearchParams();
      if (library) params.set("library", library);
      if (title) params.set("title", title);
      if (season !== null && season !== undefined) params.set("season", String(season));
      if (search) params.set("search", search);
      params.set("limit", String(limit));
      params.set("offset", String(offset));
      params.set("sort", sort);
      if (pinned) params.set("pinned", "1");

      const response = await api.get<{
        status: string;
        slots: SlotSummary[];
        total: number;
        limit: number;
        offset: number;
      }>(`/backups/slots?${params}`);
      return response.data;
    },
  });
}

async function readSlot(slotKey: string) {
  const params = new URLSearchParams({ slot_key: slotKey });
  const response = await api.get<{ status: string } & SlotDetail>(`/backups/slot?${params}`);
  return response.data;
}

export function useBackupSlot(slotKey: string | null) {
  return useQuery({
    queryKey: [KEY, "slot", slotKey],
    queryFn: () => readSlot(slotKey!),
    enabled: Boolean(slotKey),
  });
}

/**
 * The newest kept version of each of several items, as ids.
 *
 * Only one version of an item can be in the library, so "restore these items"
 * means the most recent version of each. Read fresh: the list a person ticked
 * may be a minute old.
 */
export function useNewestVersions() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (slotKeys: string[]) => {
      const slots = await Promise.all(
        slotKeys.map((slotKey) =>
          queryClient.fetchQuery({
            queryKey: [KEY, "slot", slotKey],
            queryFn: () => readSlot(slotKey),
            staleTime: 0,
          })
        )
      );
      return slots
        .map((slot) => slot.captures[0]?.capture_id)
        .filter((id): id is string => Boolean(id));
    },
  });
}

export function useUnsortedBackups(enabled = false) {
  return useQuery({
    queryKey: [KEY, "unsorted"],
    queryFn: async () => {
      const response = await api.get<{ status: string; captures: Capture[] }>("/backups/unsorted");
      return response.data.captures;
    },
    enabled,
  });
}

/**
 * Everything a restore or an undo changes, in one place.
 *
 * Both swap files inside a library, which is what Explore compares and what
 * the file manager lists, so every view of the library is told as well. A
 * restore is not a transfer and never appears in Transfers.
 */
const TOUCHED_BY_A_SWAP = [KEY, "explore", "library", "local-files", "media-files", "storage"];

function useSwapRefresh() {
  const queryClient = useQueryClient();
  return () => {
    for (const key of TOUCHED_BY_A_SWAP) queryClient.invalidateQueries({ queryKey: [key] });
  };
}

/** What a refused restore or undo said about who is watching, if that is why. */
export function watchingFrom(error: unknown): WatchingStream[] | null {
  const data = (
    error as {
      response?: {
        data?: {
          playback?: string;
          watching?: WatchingStream[];
          plan?: { playback?: string; watching?: WatchingStream[] };
        };
      };
    }
  )?.response?.data;
  if (data?.plan?.playback === "watched") return data.plan.watching ?? [];
  if (data?.playback === "watched") return data.watching ?? [];
  return null;
}

/** Restore one or more versions as one Backup Engine run. */
export function useRestore() {
  const refresh = useSwapRefresh();
  return useMutation({
    mutationFn: async ({
      captureIds,
      files,
      ignorePlayback,
    }: {
      captureIds: string[];
      files?: string[];
      ignorePlayback?: boolean;
    }) => {
      const response = await api.post<RestoreAnswer>("/backups/restore", {
        capture_ids: captureIds,
        ...(files && captureIds.length === 1 ? { files } : {}),
        ...(ignorePlayback ? { ignore_playback: true } : {}),
      });
      return response.data;
    },
    // Refreshed on a refusal too: a refused restore is still a run in the list.
    onSettled: refresh,
  });
}

/** Undo a restore: every file goes back to where it was before it. */
export function useUndoRestore() {
  const refresh = useSwapRefresh();
  return useMutation({
    mutationFn: async ({ runId, ignorePlayback }: { runId: string; ignorePlayback?: boolean }) => {
      const response = await api.post<UndoAnswer>(
        `/backups/runs/${encodeURIComponent(runId)}/undo`,
        ignorePlayback ? { ignore_playback: true } : {}
      );
      return response.data;
    },
    onSettled: refresh,
  });
}

/* ===== The Backup Engine's runs ===== */

/**
 * Refresh the run views when the engine says a run changed.
 *
 * Realtime is opt-in, so the queries below also poll while something is live;
 * the socket only makes the same refresh arrive sooner.
 */
export function useBackupRunEvents() {
  const queryClient = useQueryClient();
  const socket = useSocket();
  useEffect(() => {
    if (!socket) return;
    const refresh = (keys: string[][]) => {
      for (const queryKey of keys) queryClient.invalidateQueries({ queryKey });
    };
    const runViews = [
      [KEY, "runs"],
      [KEY, "run"],
      [KEY, "coverage"],
    ];
    const onRun = (payload?: { run?: { live?: boolean; kind?: string } }) => {
      const run = payload?.run;
      if (!run || run.live) return refresh(runViews);
      // A run that ended changed what is kept. A restore or undo that ended
      // also changed the library, so every list of it has to be read again.
      const swap = run.kind === "restore" || run.kind === "undo";
      refresh(swap ? TOUCHED_BY_A_SWAP.map((key) => [key]) : [[KEY]]);
    };
    const onRecord = () => refresh(runViews);
    const everything = () => refresh([[KEY]]);
    socket.on("backup_run", onRun);
    socket.on("backup_run_event", onRecord);
    socket.on("backup_retention", everything);
    return () => {
      socket.off("backup_run", onRun);
      socket.off("backup_run_event", onRecord);
      socket.off("backup_retention", everything);
    };
  }, [queryClient, socket]);
}

export interface RunFilters {
  kind?: string[];
  state?: string[];
  search?: string;
  library?: string | null;
  title?: string | null;
  season?: number | null;
  limit?: number;
  offset?: number;
}

export function useBackupRuns(filters: RunFilters, enabled = true) {
  const { kind, state, search, library, title, season, limit = 50, offset = 0 } = filters;
  return useQuery({
    queryKey: [KEY, "runs", kind, state, search, library, title, season, limit, offset],
    queryFn: async () => {
      const params = new URLSearchParams();
      if (kind?.length) params.set("kind", kind.join(","));
      if (state?.length) params.set("state", state.join(","));
      if (search) params.set("search", search);
      if (library) params.set("library", library);
      if (title) params.set("title", title);
      if (season !== null && season !== undefined) params.set("season", String(season));
      params.set("limit", String(limit));
      params.set("offset", String(offset));
      const response = await api.get<{ status: string } & BackupRunList>(`/backups/runs?${params}`);
      return response.data;
    },
    enabled,
    placeholderData: keepPreviousData,
    // A waiting or working run moves by itself: keep looking while one is shown.
    refetchInterval: (query) => (query.state.data?.runs.some((run) => run.live) ? 4000 : false),
  });
}

export function useBackupRun(runId: string | null) {
  return useQuery({
    queryKey: [KEY, "run", runId],
    queryFn: async () => {
      const response = await api.get<{ status: string; run: BackupRunDetail }>(
        `/backups/runs/${encodeURIComponent(runId!)}`
      );
      return response.data.run;
    },
    enabled: Boolean(runId),
    refetchInterval: (query) => (query.state.data?.live ? 3000 : false),
  });
}

/** The flow as data: stages, kinds of run, states, record names. */
export function useBackupCatalogue() {
  return useQuery({
    queryKey: [KEY, "engine"],
    queryFn: async () => {
      const response = await api.get<{ status: string } & BackupCatalogue>("/backups/engine");
      return response.data;
    },
    staleTime: Infinity,
  });
}

/** What has really run on this machine, counted from the records. */
export function useBackupCoverage(enabled = true) {
  return useQuery({
    queryKey: [KEY, "coverage"],
    queryFn: async () => {
      const response = await api.get<{ status: string } & BackupCoverage>(
        "/backups/engine/coverage"
      );
      return response.data;
    },
    enabled,
    staleTime: 1000 * 30,
  });
}

/** One version with its files and every run that touched it. */
export function useBackupCapture(captureId: string | null) {
  return useQuery({
    queryKey: [KEY, "capture", captureId],
    queryFn: async () => {
      const response = await api.get<{ status: string; capture: Capture }>(
        `/backups/captures/${encodeURIComponent(captureId!)}`
      );
      return response.data.capture;
    },
    enabled: Boolean(captureId),
  });
}

/**
 * A kept file and the file the library holds now, read side by side: length
 * and every video, audio and subtitle track. Asked only when the comparison
 * is opened, and kept for the session: neither file changes while it is open.
 */
export function useCompareVersion(captureId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: [KEY, "compare", captureId],
    queryFn: async () => {
      const response = await api.post<VersionComparison & { status: string }>(
        `/backups/captures/${encodeURIComponent(captureId!)}/compare`,
        {}
      );
      return response.data;
    },
    enabled: enabled && Boolean(captureId),
    staleTime: 10 * 60_000,
    retry: false,
    refetchOnWindowFocus: false,
  });
}

/* ===== Kept versions of one title, for Explore ===== */

/**
 * Every kept version of one title, with a count per episode.
 *
 * One request per open title (or season), never one per row: the list of
 * episodes reads its markers out of `episodes`.
 */
export function useBackupsForMedia(
  mediaType: string | null | undefined,
  folder: string | null | undefined,
  season?: number | null
) {
  return useQuery({
    queryKey: [KEY, "for-media", mediaType, folder, season ?? null],
    queryFn: async () => {
      const params = new URLSearchParams({ media_type: mediaType!, folder: folder! });
      if (season !== null && season !== undefined) params.set("season", String(season));
      const response = await api.get<{ status: string } & MediaVersions>(
        `/backups/for-media?${params}`
      );
      return response.data;
    },
    // A folder name with a slash is not one title: nothing to ask about.
    enabled: Boolean(mediaType && folder && !folder.includes("/")),
    staleTime: 1000 * 20,
  });
}

export function usePinCapture() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ captureId, pinned }: { captureId: string; pinned: boolean }) => {
      const response = await api.post<{ status: string; message: string }>(
        `/backups/captures/${captureId}/pin`,
        { pinned }
      );
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [KEY] }),
  });
}

// Deleting a single version has no hook of its own either. Every deletion on
// the page — one version, fifty, or the whole unidentified bucket — goes
// through `useDeletePreview` then `useDeleteBackups`, so the count and the size
// are always shown first. `POST /backups/captures/<id>/delete` still exists for
// API callers; it removes the files and the index entry together.

/** Selection for a bulk delete: the versions ticked, by id. */
export interface DeleteSelection {
  capture_ids: string[];
  include_pinned?: boolean;
  /**
   * What the review list said about each version (`id → link state`). The
   * server holds back any whose link has changed since.
   */
  seen_links?: Record<string, string>;
}

/** Reads only. Deleting a backup has no undo, so the numbers come first. */
export function useDeletePreview() {
  return useMutation({
    mutationFn: async (selection: DeleteSelection) => {
      const response = await api.post<{ status: string } & DeletePreview>(
        "/backups/delete/preview",
        selection
      );
      return response.data;
    },
  });
}

export function useDeleteBackups() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (selection: DeleteSelection) => {
      const response = await api.post<{ status: string } & DeleteResult>(
        "/backups/delete",
        selection
      );
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [KEY] }),
  });
}

// Clearing the unidentified bucket deliberately has no hook of its own. It is
// a permanent deletion like any other, so the page runs it through the same
// preview-then-confirm path (`useDeletePreview` + `useDeleteBackups`) rather
// than firing a one-click endpoint that erased the whole bucket on a misclick.

/** The auto-delete rule as saved, with each part in a sentence. */
export function useRetentionRule(enabled = true) {
  return useQuery({
    queryKey: [KEY, "retention"],
    queryFn: async () => {
      const response = await api.get<{ status: string; retention: RetentionRule }>(
        "/backups/retention"
      );
      return response.data.retention;
    },
    enabled,
  });
}

/**
 * The auto-delete queue: what the saved rule removes on its next run, and
 * within `days` if nothing changed until then. The server works it out; any
 * change to Backups (a pin, a delete, a restore, a new rule) asks again.
 */
export function useAutoDeleteQueue(days: number, enabled = true) {
  return useQuery({
    queryKey: [KEY, "retention-queue", days],
    queryFn: async () => {
      const response = await api.get<{ status: string } & AutoDeleteQueue>(
        `/backups/retention/queue?days=${days}`
      );
      return response.data;
    },
    enabled,
    placeholderData: keepPreviousData,
  });
}

/** Saved in the database, so it survives a restart and the background job sees it. */
export function useSaveRetention() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: RetentionInput) => {
      const response = await api.post<{
        status: string;
        message: string;
        retention: RetentionRule;
      }>("/backups/retention", input);
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: [KEY] });
      // The same values are listed under Settings.
      queryClient.invalidateQueries({ queryKey: ["config"] });
    },
  });
}

export function useRebuildIndex() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (options?: { accept_empty?: boolean }) => {
      const response = await api.post<{ status: string } & RebuildResult>(
        "/backups/rebuild",
        options ?? {}
      );
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [KEY] }),
  });
}

/* ===== The index, its links, and what to look at ===== */

export interface IndexFilters {
  /** A library, or `none` for versions that belong to no library. */
  library?: string;
  group?: LinkGroup;
  state?: string;
  search?: string;
  pinned?: boolean;
  /** One title, by its folder in the library. */
  title?: string;
  season?: number;
  /** `S01E02`, `movie` or `extras`. */
  episode?: string;
}

/** How many titles one page of the Backups list holds. */
const TITLES_PER_PAGE = 60;

/**
 * Every kept version, its files, and where each belongs in the library.
 *
 * The server sorts everything that matches and hands it out a page of whole
 * titles at a time, so a title is never cut in two and nothing is out of
 * reach, however many versions there are. `data` is every page loaded so far
 * as one list; `fetchMore` asks for the next titles.
 */
export function useBackupIndex(filters: IndexFilters, sort: SlotSort = "recent", enabled = true) {
  const { library, group, state, search, pinned = false, title, season, episode } = filters;
  const query = useInfiniteQuery({
    queryKey: [KEY, "index", library, group, state, search, pinned, title, season, episode, sort],
    initialPageParam: 0,
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams({
        titles_limit: String(TITLES_PER_PAGE),
        titles_offset: String(pageParam),
        sort,
      });
      if (library) params.set("library", library);
      if (group) params.set("group", group);
      if (state) params.set("state", state);
      if (search) params.set("search", search);
      if (pinned) params.set("pinned", "1");
      if (title) params.set("title", title);
      if (season !== undefined) params.set("season", String(season));
      if (episode) params.set("episode", episode);
      const response = await api.get<{ status: string } & BackupIndex>(`/backups/index?${params}`);
      return response.data;
    },
    getNextPageParam: (last) => {
      const next = (last.titles_offset ?? 0) + (last.titles_shown ?? 0);
      return last.titles_shown && next < (last.titles_total ?? 0) ? next : undefined;
    },
    enabled,
    placeholderData: keepPreviousData,
  });
  const pages = query.data?.pages;
  const data = useMemo<BackupIndex | undefined>(() => {
    if (!pages || pages.length === 0) return undefined;
    return {
      ...pages[0],
      versions: pages.flatMap((page) => page.versions),
      titles_shown: pages.reduce((sum, page) => sum + (page.titles_shown ?? 0), 0),
    };
  }, [pages]);
  return {
    data,
    isLoading: query.isLoading,
    isPlaceholderData: query.isPlaceholderData,
    error: query.error,
    refetch: query.refetch,
    hasMore: Boolean(query.hasNextPage),
    fetchMore: query.fetchNextPage,
    fetchingMore: query.isFetchingNextPage,
  };
}

/** The versions of the same movie or episode as one version, itself included. */
export function useSameSlotVersions(captureId: string | null) {
  return useQuery({
    queryKey: [KEY, "index", "same-as", captureId],
    queryFn: async () => {
      // Every version of that one movie or episode: the server does not page this.
      const params = new URLSearchParams({ same_as: captureId ?? "" });
      const response = await api.get<{ status: string } & BackupIndex>(`/backups/index?${params}`);
      return response.data.versions;
    },
    enabled: Boolean(captureId),
  });
}

/**
 * What "keep the newest N" would delete out of the ticked versions. Reads
 * only. Asked again for every N and never served from an old answer: the list
 * on screen is what "Delete" sends.
 */
export function useKeepNewestPreview(captureIds: string[], keep: number) {
  return useQuery({
    queryKey: [KEY, "keep-newest", captureIds, keep],
    queryFn: async () => {
      const response = await api.post<{ status: string } & KeepNewestPreview>(
        "/backups/keep-newest/preview",
        { capture_ids: captureIds, keep }
      );
      return response.data;
    },
    enabled: captureIds.length > 0,
    staleTime: 0,
    gcTime: 0,
  });
}

/** Deletes the list the preview showed (`approved`) and nothing else. */
export function useKeepNewestApply() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (asked: { capture_ids: string[]; keep: number; approved: string[] }) => {
      const response = await api.post<RetentionRunResult & { status: string; message: string }>(
        "/backups/keep-newest/apply",
        asked
      );
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [KEY] }),
  });
}

/** Versions with no clean place to go back to, and what is no version at all. */
export function useBackupReview(enabled = true) {
  return useQuery({
    queryKey: [KEY, "review"],
    queryFn: async () => {
      const response = await api.get<{ status: string } & BackupReview>("/backups/review");
      return response.data;
    },
    enabled,
  });
}

/** Compare the Backups folder with the index now. Moves and deletes no file. */
export function useCheckBackupIndex() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const response = await api.post<IndexCheckResult>("/backups/check");
      return response.data;
    },
    // Refreshed on a refusal too: the status line then says what went wrong.
    // Not returned, so the answer shows at once and not after every list is read.
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: [KEY] });
    },
  });
}

/** Remove chosen leftovers. The server reads each one again before it does. */
export function useRemoveLeftovers() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (paths: string[]) => {
      const response = await api.post<LeftoversResult>("/backups/leftovers/delete", {
        paths,
        confirm: true,
      });
      return response.data;
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: [KEY] });
    },
  });
}

/** What the rule (as saved, or with these values) would remove now. Reads only. */
export function useRetentionPreview() {
  return useMutation({
    mutationFn: async (input: RetentionInput) => {
      const response = await api.post<{ status: string } & RetentionPreview>(
        "/backups/retention/preview",
        input
      );
      return response.data;
    },
  });
}

/**
 * Run the rule now, by hand. Works even when auto-delete is switched off.
 *
 * `approved` is the list the preview showed. The server removes only those,
 * and only the ones the rule still chooses: a backup that arrived after the
 * preview is never removed by this click.
 */
export function useRetentionApply() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: RetentionInput & { approved: string[] }) => {
      const response = await api.post<RetentionRunResult>("/backups/retention/apply", input);
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [KEY] }),
  });
}

/* ===== History ===== */

/**
 * What the Backups feature has done, read from the activity trail.
 *
 * Read from the trail rather than from a table of its own because the trail is
 * already the record of who did what, and a second store would immediately
 * disagree with it. The lens filters are sent to the server as a list of
 * actions so the total and the paging describe the filtered set — filtering in
 * the browser would page over rows it then threw away.
 */
export function useBackupHistory(lens: HistoryLens, limit = 25, offset = 0) {
  const actions = HISTORY_LENS_ACTIONS[lens];
  return useQuery({
    queryKey: [KEY, "history", lens, limit, offset],
    queryFn: () =>
      activityApi.list({
        ...(actions.length ? { action: actions.join(",") } : { group: "backup" }),
        limit,
        offset,
      }),
    placeholderData: keepPreviousData,
    staleTime: 1000 * 15,
  });
}

/**
 * Deletions the automatic cleanup made that this browser has not acknowledged.
 *
 * The marker is the in-app half of the promise that an unattended deletion
 * announces itself; Discord is the other half. Acknowledgement is stored per
 * browser rather than on the server on purpose — it is "have *I* seen this",
 * and one admin dismissing it should not hide it from another.
 */
const SEEN_KEY = "dragoncp.backups.retention-seen";

function lastSeen(): string | null {
  try {
    return window.localStorage.getItem(SEEN_KEY);
  } catch {
    // Private browsing, or storage disabled. Showing the marker every time is
    // the safe failure: over-reporting a deletion is recoverable, missing one
    // is the thing this exists to prevent.
    return null;
  }
}

export function markRetentionSeen() {
  try {
    window.localStorage.setItem(SEEN_KEY, nowIso());
  } catch {
    /* nothing to do — the marker simply stays up */
  }
}

/**
 * Asks for the endpoint's whole page rather than a token few.
 *
 * The banner states how many versions were deleted, so a short page would
 * understate a number about lost data — the one place rounding down is worse
 * than saying nothing. 200 is the server's cap, which is far more sweeps than
 * accumulate between two visits in practice; `truncated` covers the case where
 * it is not, so the figure reads "200+" rather than as an exact count that
 * happens to be wrong.
 */
const UNSEEN_PAGE = 200;

export function useUnseenRetention() {
  const seen = lastSeen();
  return useQuery({
    queryKey: [KEY, "retention-unseen", seen],
    queryFn: async () => {
      const page = await activityApi.list({
        action: "backup.retention_apply",
        limit: UNSEEN_PAGE,
      });
      const fresh = seen ? page.entries.filter((entry) => entry.occurred_at > seen) : page.entries;
      const versions = fresh.reduce((total, entry) => {
        const detail = (entry.detail ?? {}) as HistoryDetail;
        return total + (detail.deleted_count ?? 0);
      }, 0);
      return {
        sweeps: fresh.length,
        versions,
        // Every entry on a full page was unseen, so there are very likely more
        // behind it that this figure does not include.
        truncated: fresh.length >= UNSEEN_PAGE,
        latest: fresh[0] ?? null,
      };
    },
    staleTime: 1000 * 30,
  });
}
