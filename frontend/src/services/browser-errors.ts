import type { AnyRouter } from "@tanstack/react-router";
import axios from "axios";
import { useAuthStore } from "@/stores/auth";

/**
 * Tells the server what broke in this page, so it stands in the log beside
 * everything else (`telemetry/browser.py`).
 *
 * Not through `api`: a report that is refused must not sign anybody out, and one
 * that fails must not be reported again.
 */

type Kind = "error" | "promise" | "screen";

/** The same error is told once in this time, and a page tells no more than this. */
const AGAIN_AFTER_MS = 10 * 60 * 1000;
const MOST = 20;

const told = new Map<string, number>();
let sent = 0;
/** The pattern of the open page. Its address can hold a title. */
let pageOf: () => string = () => "";

/** The server has these already, or nothing is wrong with the page. */
function isNotOurs(error: unknown, message: string): boolean {
  return (
    axios.isAxiosError(error) ||
    axios.isCancel(error) ||
    (error instanceof DOMException && error.name === "AbortError") ||
    message.startsWith("ResizeObserver loop")
  );
}

export function reportBrowserError(kind: Kind, error: unknown, more = ""): void {
  try {
    const message = error instanceof Error ? `${error.name}: ${error.message}` : String(error);
    const { token, mustChangePassword } = useAuthStore.getState();
    if (!token || mustChangePassword || isNotOurs(error, message)) return;
    const now = Date.now();
    if (sent >= MOST || now - (told.get(message) ?? -Infinity) < AGAIN_AFTER_MS) return;
    told.set(message, now);
    sent += 1;
    const stack = [error instanceof Error ? error.stack : "", more].filter(Boolean).join("\n");
    void fetch(`${import.meta.env.VITE_API_URL || "/api"}/browser-errors`, {
      method: "POST",
      keepalive: true,
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({
        kind,
        message: message.slice(0, 300),
        stack: stack.slice(0, 2000),
        page: pageOf(),
        version: __APP_VERSION__,
        browser: navigator.userAgent.slice(0, 200),
        width: window.innerWidth,
      }),
    }).catch(() => undefined);
  } catch {
    // Telling about an error must never be the next one.
  }
}

export function watchForErrors(router: AnyRouter): void {
  pageOf = () => String(router.state.matches.at(-1)?.routeId ?? "");
  window.addEventListener("error", (event) => {
    // A picture that does not load has no error and no message.
    if (event.error || event.message) {
      reportBrowserError(
        "error",
        event.error ?? event.message,
        `${event.filename}:${event.lineno}`
      );
    }
  });
  window.addEventListener("unhandledrejection", (event) => {
    reportBrowserError("promise", event.reason);
  });
}
