import { useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import api from "@/lib/api";
import { toast } from "sonner";
import { useRuntimeStatus, useSettings } from "@/hooks/useConfig";
import type { SettingsResponse, Transfer } from "@/lib/api-types";
import {
  connectSocket,
  disconnectSocket,
  getSocket,
  onAlertsChanged,
  onRenameCompleted,
  onRenameWebhookReceived,
  onSyncRunEvent,
  onSyncRunUpdated,
  onTransferComplete,
  onTransferPromoted,
  onTransferQueued,
  onTransferUpdate,
  onWebhookCaptured,
  onWebhookReceived,
  sendActivityPing,
  type TransferUpdate,
  type WebhookCapturedEvent,
} from "@/services/socket";
import { useRuntimeStore } from "@/stores/runtime";

const ACTIVITY_EVENTS: Array<keyof DocumentEventMap> = ["click", "keydown", "submit", "touchstart"];

function buildRealtimeStatusMessage(payload: TransferUpdate): string {
  if (payload.message) return payload.message;
  if (payload.progress) return payload.progress;
  return `Transfer update for ${payload.transfer_id}`;
}

function buildWebhookToastMessage(payload: WebhookCapturedEvent): string {
  if (payload.message) return payload.message;
  if (payload.title) return `Webhook captured for ${payload.title}`;
  return "Webhook captured";
}

export function useRuntimeController() {
  const {
    backendReachable,
    backendError,
    sshConnected,
    realtimeRequested,
    socketConnected,
    socketError,
    connectionState,
    lastActivityAt,
    timeoutMinutes,
    wasAutoDisconnected,
    configChanged,
    liveActivityMessage,
    liveActivityType,
    liveActivityAt,
    setAutoDisconnected,
    setConfigChanged,
    setRealtimeRequested,
    setSocketConnected,
    setSocketError,
    markActivity,
    clearLiveActivity,
  } = useRuntimeStore();

  /**
   * Minutes left before the realtime connection idles out.
   *
   * Driven by a ticking clock rather than read from `Date.now()` while
   * rendering. Computing it in a memo keyed on the last activity meant it only
   * ever changed when activity happened — so the countdown in the status
   * popover sat on the same number instead of counting down.
   */
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!socketConnected) return;
    const tick = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(tick);
  }, [socketConnected]);

  const minutesRemaining = useMemo(() => {
    if (!socketConnected) return 0;
    const remainingMs = timeoutMinutes * 60 * 1000 - (now - lastActivityAt);
    return Math.max(0, Math.floor(remainingMs / 60000));
  }, [lastActivityAt, now, socketConnected, timeoutMinutes]);

  const enableRealtime = () => {
    if (socketConnected) return;
    setAutoDisconnected(false);
    setConfigChanged(false);
    setSocketError(null);
    setRealtimeRequested(true);
    connectSocket();
    toast.success("Realtime updates enabled.");
  };

  const disableRealtime = () => {
    setAutoDisconnected(false);
    setConfigChanged(false);
    setSocketError(null);
    setRealtimeRequested(false);
    setSocketConnected(false);
    disconnectSocket();
    clearLiveActivity();
    toast.info("Realtime updates disabled.");
  };

  const reconnectRealtime = () => {
    setAutoDisconnected(false);
    setConfigChanged(false);
    setSocketError(null);
    setRealtimeRequested(true);
    connectSocket();
  };

  const extendSession = () => {
    if (!socketConnected) return;
    markActivity();
    sendActivityPing();
    toast.success("Realtime session extended.");
  };

  return {
    backendReachable,
    backendError,
    sshConnected,
    realtimeRequested,
    socketConnected,
    socketError,
    connectionState,
    timeoutMinutes,
    minutesRemaining,
    wasAutoDisconnected,
    configChanged,
    liveActivityMessage,
    liveActivityType,
    liveActivityAt,
    enableRealtime,
    disableRealtime,
    reconnectRealtime,
    extendSession,
  };
}

/**
 * The realtime idle timeout, from whichever shape the server answered with.
 *
 * Tolerates the grouped response, the flat map the previous backend returned,
 * and anything else — returning undefined rather than throwing. A settings
 * lookup is not worth crashing an application shell over.
 */
function readTimeoutSetting(settings: unknown): string | number | undefined {
  if (!settings || typeof settings !== "object") return undefined;

  const grouped = (settings as SettingsResponse).groups;
  if (Array.isArray(grouped)) {
    for (const group of grouped) {
      const found = group?.settings?.find(
        (setting) => setting?.key === "WEBSOCKET_TIMEOUT_MINUTES"
      );
      if (found && (typeof found.value === "string" || typeof found.value === "number")) {
        return found.value;
      }
    }
    return undefined;
  }

  const flat = (settings as Record<string, unknown>).WEBSOCKET_TIMEOUT_MINUTES;
  return typeof flat === "string" || typeof flat === "number" ? flat : undefined;
}

export function useRuntimeConnection() {
  const queryClient = useQueryClient();
  const {
    data: runtimeStatus,
    error: runtimeStatusError,
    isError: runtimeStatusIsError,
  } = useRuntimeStatus();
  const { data: settings } = useSettings();
  const {
    realtimeRequested,
    socketConnected,
    lastActivityAt,
    timeoutMinutes,
    setBackendReachable,
    setSshConnected,
    setSocketConnected,
    setSocketError,
    markActivity,
    setTimeoutMinutes,
    setAutoDisconnected,
    setConfigChanged,
    setLiveActivity,
  } = useRuntimeStore();
  const warningShownRef = useRef(false);
  const hasCheckedTransferRef = useRef(false);
  const lastTransferActivityRef = useRef(0);

  useEffect(() => {
    if (runtimeStatus?.runtime_status) {
      setBackendReachable(true, null);
      setSshConnected(runtimeStatus.runtime_status.ssh_connected);
    }
  }, [runtimeStatus, setBackendReachable, setSshConnected]);

  useEffect(() => {
    if (!runtimeStatusIsError) return;
    const message =
      runtimeStatusError instanceof Error ? runtimeStatusError.message : "Backend unavailable";
    setBackendReachable(false, message);
  }, [runtimeStatusError, runtimeStatusIsError, setBackendReachable]);

  // The realtime idle timeout the server is enforcing. It is a database
  // setting now, so both sides read the same number — it used to live in the
  // browser session, where the server's own cleanup thread could not see it.
  //
  // This hook wraps every authenticated route, so it must survive a response
  // it does not recognise rather than taking the whole app down with it. A
  // backend still running the previous code answers /api/config with a flat
  // map and no `groups` at all, which is exactly the shape that white-screened
  // it during a partial deploy.
  const configuredTimeout = readTimeoutSetting(settings);

  useEffect(() => {
    const timeoutValue = Number(configuredTimeout ?? 30);
    if (!Number.isNaN(timeoutValue) && timeoutValue > 0) {
      setTimeoutMinutes(timeoutValue);
    }
  }, [configuredTimeout, setTimeoutMinutes]);

  useEffect(() => {
    if (!realtimeRequested) {
      return;
    }

    const socket = connectSocket();
    if (!socket) {
      setSocketError("No auth token available for realtime session");
      return;
    }

    const onConnect = () => {
      setSocketConnected(true);
      setSocketError(null);
      setConfigChanged(false);
      warningShownRef.current = false;
      hasCheckedTransferRef.current = false;
      markActivity();
    };

    const onDisconnect = (reason: string) => {
      setSocketConnected(false);
      if (reason !== "io client disconnect" && realtimeRequested) {
        setSocketError(reason);
      }
    };

    const onConnectError = (error: Error) => {
      setSocketError(error.message);
    };

    socket.on("connect", onConnect);
    socket.on("disconnect", onDisconnect);
    socket.on("connect_error", onConnectError);

    if (socket.connected) {
      onConnect();
    }

    return () => {
      socket.off("connect", onConnect);
      socket.off("disconnect", onDisconnect);
      socket.off("connect_error", onConnectError);
    };
  }, [markActivity, realtimeRequested, setConfigChanged, setSocketConnected, setSocketError]);

  useEffect(() => {
    if (!socketConnected) return;

    let throttled = false;
    const onActivity = () => {
      if (throttled) return;
      throttled = true;
      markActivity();
      sendActivityPing();
      window.setTimeout(() => {
        throttled = false;
      }, 1500);
    };

    ACTIVITY_EVENTS.forEach((eventName) => {
      document.addEventListener(eventName, onActivity);
    });

    return () => {
      ACTIVITY_EVENTS.forEach((eventName) => {
        document.removeEventListener(eventName, onActivity);
      });
    };
  }, [markActivity, socketConnected]);

  useEffect(() => {
    if (!realtimeRequested) return;

    const socket = getSocket() ?? connectSocket();
    if (!socket) return;

    const unbindWebhookCaptured = onWebhookCaptured((payload) => {
      const message = buildWebhookToastMessage(payload);
      setLiveActivity("webhook", message);
      toast.info(message);
      queryClient.invalidateQueries({ queryKey: ["webhooks"] });
    });

    const unbindTestWebhook = onWebhookReceived((payload) => {
      const message = payload?.message || "Webhook connectivity verified";
      setLiveActivity("webhook", message);
      toast.info(message);
    });

    const unbindRenameReceived = onRenameWebhookReceived((payload) => {
      const message = payload.series_title
        ? `Rename webhook captured for ${payload.series_title}`
        : "Rename webhook captured";
      setLiveActivity("rename", message);
      toast.info(message);
      queryClient.invalidateQueries({ queryKey: ["webhooks", "rename"] });
    });

    const unbindRenameCompleted = onRenameCompleted((payload) => {
      const message = payload.message || "Rename flow completed";
      setLiveActivity("rename", message);
      // A rename pressed in Explore is reported there, with Sonarr's answer;
      // a second message here would say the same thing twice.
      if (payload.trigger_kind !== "manual") {
        if (payload.dry_run || payload.status === "partial") toast.warning(message);
        else if (payload.status === "failed") toast.error(message);
        else toast.success(message);
      }
      queryClient.invalidateQueries({ queryKey: ["webhooks", "rename"] });
    });

    // A run changes several times a step, so its queries refresh at most once a
    // second and a half each; the polling in useSync is the floor either way.
    const lastRefresh = new Map<string, number>();
    const refreshSoon = (key: string, queryKey: unknown[]) => {
      const now = Date.now();
      if (now - (lastRefresh.get(key) ?? 0) < 1500) return;
      lastRefresh.set(key, now);
      queryClient.invalidateQueries({ queryKey });
    };

    const unbindTransferUpdate = onTransferUpdate((payload) => {
      // Patch the active-transfers cache app-wide so the sidebar progress dock,
      // top navbar icon/popover, and dashboard stay live on every page.
      const stats = payload.stats;
      let matched = false;
      queryClient.setQueryData(
        ["transfers", "active"],
        (previous: { transfers: Transfer[] } | undefined) => {
          if (!previous?.transfers) return previous;
          const next = previous.transfers.map((transfer) => {
            if (transfer.id !== payload.transfer_id) return transfer;
            matched = true;
            return {
              ...transfer,
              status: payload.status || transfer.status,
              progress: payload.progress ?? transfer.progress,
              log_count: payload.log_count ?? transfer.log_count,
              ...(stats ?? {}),
            };
          });
          return matched ? { ...previous, transfers: next } : previous;
        }
      );
      if (!matched) {
        refreshSoon("active-transfers", ["transfers", "active"]);
      }

      const now = Date.now();
      if (now - lastTransferActivityRef.current < 2000) return;
      lastTransferActivityRef.current = now;
      setLiveActivity("transfer", buildRealtimeStatusMessage(payload));
    });

    const unbindTransferQueued = onTransferQueued((payload) => {
      const message = buildRealtimeStatusMessage(payload);
      setLiveActivity("transfer", message);
      toast.info(message);
      queryClient.invalidateQueries({ queryKey: ["transfers"] });
      queryClient.invalidateQueries({ queryKey: ["webhooks"] });
      refreshSoon("runs", ["sync", "runs"]);
    });

    const unbindTransferPromoted = onTransferPromoted((payload) => {
      const message = buildRealtimeStatusMessage(payload);
      setLiveActivity("transfer", message);
      toast.success(message);
      queryClient.invalidateQueries({ queryKey: ["transfers"] });
      queryClient.invalidateQueries({ queryKey: ["webhooks"] });
      refreshSoon("runs", ["sync", "runs"]);
    });

    const unbindTransferComplete = onTransferComplete((payload) => {
      const message = buildRealtimeStatusMessage(payload);
      setLiveActivity("transfer", message);
      if (payload.status === "failed") {
        toast.error(message);
      } else {
        toast.success(message);
      }
      queryClient.invalidateQueries({ queryKey: ["transfers"] });
      queryClient.invalidateQueries({ queryKey: ["webhooks"] });
      refreshSoon("runs", ["sync", "runs"]);
    });

    const unbindSyncRunUpdated = onSyncRunUpdated((payload) => {
      refreshSoon("runs", ["sync", "runs"]);
      refreshSoon(`run:${payload.run_id}`, ["sync", "run", payload.run_id]);
    });

    const unbindSyncRunEvent = onSyncRunEvent((payload) => {
      refreshSoon(`run:${payload.run_id}`, ["sync", "run", payload.run_id]);
    });

    const unbindAlertsChanged = onAlertsChanged((payload) => {
      const previous = queryClient.getQueryData<{ open: number }>(["alerts", "summary"]);
      queryClient.setQueryData(["alerts", "summary"], payload);
      queryClient.invalidateQueries({ queryKey: ["alerts", "list"] });
      if (previous && payload.open > previous.open) {
        const message = "Something needs a person — see Notifications.";
        setLiveActivity("info", message);
        toast.warning(message);
      }
    });

    return () => {
      unbindSyncRunUpdated();
      unbindSyncRunEvent();
      unbindAlertsChanged();
      unbindWebhookCaptured();
      unbindTestWebhook();
      unbindRenameReceived();
      unbindRenameCompleted();
      unbindTransferUpdate();
      unbindTransferQueued();
      unbindTransferPromoted();
      unbindTransferComplete();
    };
  }, [queryClient, realtimeRequested, setLiveActivity]);

  useEffect(() => {
    const interval = window.setInterval(async () => {
      if (!socketConnected) return;

      const elapsedMs = Date.now() - lastActivityAt;
      const timeoutMs = timeoutMinutes * 60 * 1000;
      const remainingMs = timeoutMs - elapsedMs;

      if (remainingMs <= 2 * 60 * 1000 && remainingMs > 60 * 1000 && !warningShownRef.current) {
        warningShownRef.current = true;
        toast.warning(
          `Realtime connection will disconnect in ${Math.ceil(remainingMs / 60000)} minute(s) due to inactivity.`
        );
      }

      if (remainingMs <= 0) {
        try {
          const response = await api.get<{
            status: string;
            transfers: unknown[];
          }>("/transfers/active");
          const hasActiveTransfers =
            Array.isArray(response.data.transfers) && response.data.transfers.length > 0;
          if (hasActiveTransfers) {
            if (!hasCheckedTransferRef.current) {
              toast.info(
                "Realtime session timeout prevented because active transfers are running."
              );
              hasCheckedTransferRef.current = true;
            }
            markActivity();
            sendActivityPing();
            return;
          }
        } catch {
          // Keep default behavior and disconnect realtime.
        }

        disconnectSocket();
        setAutoDisconnected(true);
        toast.info(
          "Realtime connection disconnected due to inactivity. Dashboard polling remains active."
        );
      }
    }, 15000);

    return () => window.clearInterval(interval);
  }, [lastActivityAt, markActivity, setAutoDisconnected, socketConnected, timeoutMinutes]);
}
