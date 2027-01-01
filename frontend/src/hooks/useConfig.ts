import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import api from "@/lib/api";
import type { ExploreSession } from "@/lib/explore-types";
import { isOutdated } from "@/lib/version";
import type { SettingsResponse } from "@/lib/api-types";
import { nowIso } from "@/lib/time";
export type {
  SettingsResponse,
  SettingDescriptor,
  SettingGroup,
  SettingStore,
  SSHConfig,
  SSHConfigResponse,
} from "@/lib/api-types";

const RUNTIME_STATUS_REFETCH_MS = 5000;
const LEGACY_DEBUG_REFETCH_MS = 30000;

let runtimeStatusEndpointUnsupported = false;

export interface RuntimeStatusResponse {
  status: string;
  runtime_status: {
    backend_reachable: boolean;
    /**
     * What the server is running. Optional because a backend that has not been
     * restarted since this was added answers without it — the caller falls back
     * to the version this bundle was built from.
     */
    version?: string;
    /**
     * Whether the server is running with every write turned into a rehearsal.
     * Optional because a backend that has not been restarted since this was
     * added answers without it — absent is read as "not in test mode", which is
     * the safe way round: it never claims a real server is a test one.
     */
    test_mode?: boolean;
    ssh_connected: boolean;
    websocket: {
      active_connections: number;
      cleanup_thread_running: boolean;
      runtime: Record<string, unknown>;
    };
    timestamp: string;
  };
}

export type BackendLogLevel = "ERROR" | "WARNING" | "INFO" | "DEBUG" | "ALL";
export type BackendLogEntryLevel = "CRITICAL" | Exclude<BackendLogLevel, "ALL">;

/** One line of the log for programs. What is empty is left out. */
export interface LogEntry {
  at: string;
  level: BackendLogEntryLevel;
  service: string;
  /** Who is speaking, in words: "Integration: Sonarr". */
  tag: string;
  message: string;
  reason?: string;
  job?: string;
  trace?: string;
  event?: string;
  outcome?: "ok" | "failed" | "skipped";
  source?: string;
  version?: string;
  facts?: Record<string, unknown>;
  error?: { type: string; trace: string; handled?: boolean };
}

export interface LogService {
  id: string;
  tag: string;
  group: string;
  about: string;
}

export interface BackendLogResponse {
  status: string;
  log_file: string;
  /** Oldest first. */
  entries: LogEntry[];
  /** The oldest line that was looked at. */
  looked_back_to: string | null;
  /** False when older lines were not looked at. */
  everything: boolean;
  last_modified: string | null;
  services: LogService[];
}

/** One record in the story of a job. */
export interface ChainEntry {
  at: string;
  service: string;
  tag: string;
  event: string | null;
  outcome: "ok" | "failed" | "skipped";
  message: string;
  reason: string | null;
  job: string | null;
  facts: Record<string, unknown> | null;
}

export type LogDownload = "people" | "programs" | "report";

interface LegacyDebugResponse {
  status: string;
  debug_info: {
    ssh_connected: boolean;
    websocket_info?: {
      active_connections?: number;
      cleanup_thread_running?: boolean;
      runtime?: Record<string, unknown>;
    };
    timestamp?: string;
  };
}

function normalizeLegacyRuntimeStatus(data: LegacyDebugResponse): RuntimeStatusResponse {
  return {
    status: data.status,
    runtime_status: {
      backend_reachable: true,
      ssh_connected: Boolean(data.debug_info?.ssh_connected),
      websocket: {
        active_connections: data.debug_info?.websocket_info?.active_connections ?? 0,
        cleanup_thread_running: Boolean(data.debug_info?.websocket_info?.cleanup_thread_running),
        runtime: data.debug_info?.websocket_info?.runtime ?? {},
      },
      timestamp: data.debug_info?.timestamp ?? nowIso(),
    },
  };
}

function runtimeStatusQueryOptions() {
  return {
    queryKey: ["runtime", "status"],
    queryFn: async () => {
      if (runtimeStatusEndpointUnsupported) {
        const fallback = await api.get<LegacyDebugResponse>("/debug");
        return normalizeLegacyRuntimeStatus(fallback.data);
      }

      try {
        const response = await api.get<RuntimeStatusResponse>("/runtime/status");
        return response.data;
      } catch (error) {
        if (axios.isAxiosError(error) && error.response?.status === 404) {
          runtimeStatusEndpointUnsupported = true;
          const fallback = await api.get<LegacyDebugResponse>("/debug");
          return normalizeLegacyRuntimeStatus(fallback.data);
        }
        throw error;
      }
    },
    refetchInterval: () =>
      runtimeStatusEndpointUnsupported ? LEGACY_DEBUG_REFETCH_MS : RUNTIME_STATUS_REFETCH_MS,
  };
}

/** Every setting, grouped, each saying which store it came from. */
export function useSettings() {
  return useQuery({
    queryKey: ["config"],
    queryFn: async () => {
      const response = await api.get<SettingsResponse>("/config");
      return response.data;
    },
  });
}

/**
 * Save the editable half.
 *
 * Environment-backed keys are refused by name rather than ignored, so a save
 * that only partly applied says which settings it did not touch instead of
 * reporting a flat success.
 */
export function useUpdateSettings() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (values: Record<string, string | number | boolean>) => {
      const response = await api.post<SettingsResponse>("/config", values);
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["config"] });
      queryClient.invalidateQueries({ queryKey: ["runtime", "status"] });
      queryClient.invalidateQueries({ queryKey: ["backups"] });
    },
  });
}

export function useRuntimeStatus() {
  return useQuery(runtimeStatusQueryOptions());
}

/**
 * The version to show: the running server's, or this bundle's if it has not
 * answered yet.
 *
 * Preferring the server means the number on screen is the one actually serving
 * requests. A cached bundle can outlive a deploy, and a version baked into it
 * would then confidently report a release that is no longer running.
 */
export function useAppVersion(): string {
  const { data } = useQuery({
    ...runtimeStatusQueryOptions(),
    select: (response) => response.runtime_status.version,
  });
  return data || __APP_VERSION__;
}

/**
 * Whether this tab is running code the server has moved on from.
 *
 * Nothing about caching causes this and nothing about caching fixes it. Asset
 * files are content-hashed and the shell is `no-cache`, so *a reload* always
 * lands on the new build — the gap is the session that never reloads. A tab
 * left open across a deploy keeps executing yesterday's JavaScript against
 * today's API for as long as it stays open.
 *
 * The comparison is deliberately narrow. Both sides must be known and real:
 * a backend too old to report its version says nothing, and `unknown` means the
 * VERSION file could not be read at build or at startup. Guessing from either
 * would nag on every poll about an update that may not exist.
 */
export function useUpdateAvailable(): { stale: boolean; running: string; available: string } {
  const { data } = useQuery({
    ...runtimeStatusQueryOptions(),
    select: (response) => response.runtime_status.version,
  });

  const running = __APP_VERSION__;
  const available = data ?? "";

  return { stale: isOutdated(running, available), running, available };
}

/**
 * Whether this server writes anything to disk.
 *
 * Reads the runtime status every page already polls, so it costs no extra
 * request. Absent means no — a backend too old to report it is far more likely
 * to be a real one than a test one, and claiming a live server is a rehearsal
 * would be the more dangerous mistake.
 */
export function useTestMode(): boolean {
  const { data } = useQuery({
    ...runtimeStatusQueryOptions(),
    select: (response) => response.runtime_status.test_mode ?? false,
  });
  return data ?? false;
}

/**
 * How the SSH session to the remote server stands: connected, the last failure,
 * and when it may try again. Reading it asks nothing of the remote server.
 */
export function useRemoteSession() {
  return useQuery({
    queryKey: ["ssh", "session"],
    queryFn: async () => {
      const response = await api.get<{ status: string; session: ExploreSession }>(
        "/explore/session"
      );
      return response.data.session;
    },
    refetchInterval: 15_000,
  });
}

export function useSSHAutoConnect() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async () => {
      const response = await api.get("/auto-connect");
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["ssh"] });
      queryClient.invalidateQueries({ queryKey: ["media"] });
      queryClient.invalidateQueries({ queryKey: ["runtime", "status"] });
    },
  });
}

export function useSSHDisconnect() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async () => {
      const response = await api.post("/disconnect");
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["ssh"] });
      queryClient.invalidateQueries({ queryKey: ["media"] });
      queryClient.invalidateQueries({ queryKey: ["runtime", "status"] });
    },
  });
}

/** One browser holding a live connection, as `/websocket/status` reports it. */
export interface LiveConnection {
  /** The first eight characters of the connection id, then "...". */
  session_id: string;
  connected_minutes_ago: number;
  last_activity_minutes_ago: number;
  timeout_minutes: number;
  // The rest arrived with the diagnostics card; an older backend omits them.
  username?: string;
  connected_seconds?: number;
  idle_seconds?: number;
  timeout_seconds?: number;
  /**
   * When the browser closes it for going unused: the configured time. The
   * server's own `timeout_seconds` is a few minutes longer, as a backstop.
   */
  idle_limit_seconds?: number;
  /** What it uses now: "websocket", "polling", or "unknown". */
  transport?: string;
}

export interface WebSocketStatus {
  active_connections: number;
  default_timeout_minutes: number;
  max_timeout_minutes: number;
  /** What a connection opened from now gets; a note when it is not set. */
  configured_timeout_minutes?: number | string;
  connection_details: LiveConnection[];
  cleanup_thread_running?: boolean;
  runtime?: {
    async_mode?: string;
    ping_interval_seconds?: number;
    ping_timeout_seconds?: number;
    verbose_logging?: boolean;
    websocket_transport_ready?: boolean;
    entrypoint?: string;
  };
  timestamp?: string;
}

export function useWebSocketStatus() {
  return useQuery({
    queryKey: ["websocket", "status"],
    queryFn: async () => {
      const response = await api.get<{
        status: string;
        websocket_status: WebSocketStatus;
      }>("/websocket/status");
      return response.data;
    },
    refetchInterval: 5000,
  });
}

export function useBackendLogs({
  level,
  service,
  search,
  autoRefresh,
}: {
  level: BackendLogLevel;
  service: string;
  search: string;
  autoRefresh: boolean;
}) {
  return useQuery({
    queryKey: ["backend-logs", level, service, search],
    queryFn: async () => {
      const response = await api.get<BackendLogResponse>("/logs", {
        params: { level, service: service || undefined, search: search || undefined, limit: 300 },
      });
      return response.data;
    },
    placeholderData: (previous) => previous,
    refetchInterval: autoRefresh ? 5000 : false,
  });
}

/** Everything recorded about one job and what it belongs to. */
export function useLogChain(job: string | null) {
  return useQuery({
    queryKey: ["log-chain", job],
    enabled: !!job,
    queryFn: async () => {
      const response = await api.get<{ entries: ChainEntry[]; cut: boolean }>("/logs/chain", {
        params: { id: job },
      });
      return response.data;
    },
  });
}

/** The log for people, the one for programs, or the report of the last week. */
export function useDownloadBackendLogs() {
  return useMutation({
    mutationFn: async (what: LogDownload) => {
      const response = await api.get<Blob>(what === "report" ? "/logs/report" : "/logs/download", {
        params: what === "report" ? { days: 7, download: 1 } : { for: what },
        responseType: "blob",
      });
      const disposition = String(response.headers["content-disposition"] ?? "");
      const match = disposition.match(
        /filename\*?=(?:UTF-8'')?["']?([^"';]+)|filename=["']?([^"';]+)/i
      );
      const filename = decodeURIComponent(match?.[1] ?? match?.[2] ?? "dragoncp.log");
      const url = URL.createObjectURL(response.data);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      return filename;
    },
  });
}
