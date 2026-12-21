import { Link } from "@tanstack/react-router";
import { IconAlertTriangle, IconChevronRight } from "@tabler/icons-react";
import { Notice } from "@/components/integrations/library-bits";
import { formatBytes } from "@/lib/units";
import type { DownloadItem } from "@/lib/downloads-types";
import type { SabState } from "@/lib/sabnzbd-types";

/** SABnzbd is off, or did not answer: one line, and the way to its settings. */
export function SabUnavailable({
  state,
  message,
  onOpenSettings,
}: {
  state: SabState | undefined;
  message: string;
  onOpenSettings: () => void;
}) {
  return (
    <Notice tone={state === "off" ? "muted" : "crit"} icon={IconAlertTriangle}>
      <span>{message || "SABnzbd did not answer."} </span>
      <button
        type="button"
        onClick={onOpenSettings}
        className="font-medium text-foreground underline-offset-2 hover:underline"
      >
        Open Connection
      </button>
    </Notice>
  );
}

const HELD_WORDS: Partial<Record<DownloadItem["state"], string>> = {
  leftover: "nothing uses it",
  stuck: "stuck or failed",
  library: "the library uses it",
  busy: "busy or recent",
  unread: "not judged yet",
};

/**
 * What a job or folder still holds on the remote server, from the Leftover
 * downloads list, with the way there. Nothing is shown for one the list does
 * not have: Sonarr or Radarr moved it into the library.
 */
export function HeldOnRemote({ item }: { item: DownloadItem | undefined }) {
  // No files means the remote folders have not been measured since it arrived.
  if (!item || item.files <= 0 || item.bytes <= 0) return null;
  return (
    <Link
      to="/remote-space"
      search={{ tab: "downloads" }}
      className="inline-flex items-center gap-0.5 rounded text-[12px] font-medium text-foreground-2 underline-offset-2 hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      title="Open Leftover downloads"
    >
      {formatBytes(item.bytes)} still on disk
      {HELD_WORDS[item.state] ? ` · ${HELD_WORDS[item.state]}` : ""}
      <IconChevronRight className="size-3.5" />
    </Link>
  );
}
