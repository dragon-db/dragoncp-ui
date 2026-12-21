import { useState } from "react";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconArrowDown,
  IconArrowUp,
  IconBolt,
  IconBroadcast,
  IconCircleDashed,
  IconCopy,
  IconDots,
  IconEye,
  IconFolderCheck,
  IconLoader2,
  IconLock,
  IconPlayerPlay,
  IconPlayerStop,
  IconQuestionMark,
  IconRefresh,
  IconTrash,
  IconWorld,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Notice, ToneChip } from "@/components/integrations/library-bits";
import type { Tone } from "@/components/integrations/library-vocab";
import {
  LOCK_WORDS,
  crossHint,
  crossWords,
  isStoppedState,
  statusLabel,
} from "@/components/integrations/qbittorrent-vocab";
import { sayDone } from "@/components/integrations/sabnzbd-vocab";
import { ConfirmDialog } from "@/components/transfers/confirm-dialog";
import { useQbitAct } from "@/hooks/useQbittorrent";
import { errorText } from "@/lib/api-error";
import type { PrivacyBy } from "@/lib/downloads-types";
import type { QbitAction, QbitState, QbitStatus, QbitTorrent } from "@/lib/qbittorrent-types";
import { cn } from "@/lib/utils";

/** qBittorrent is off, or did not answer: one line, and the way to its settings. */
export function QbitUnavailable({
  state,
  message,
  onOpenSettings,
}: {
  state: QbitState | undefined;
  message: string;
  onOpenSettings: () => void;
}) {
  return (
    <Notice tone={state === "off" ? "muted" : "crit"} icon={IconAlertTriangle}>
      <span>{message || "qBittorrent did not answer."} </span>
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

/**
 * Private or public badge: amber lock for private, sky globe for public,
 * dashed amber question mark when unknown (treated as private).
 */
export function PrivacyBadge({
  item,
  size = "default",
}: {
  item: { private: boolean | null; privacy_by?: PrivacyBy };
  size?: "default" | "sm";
}) {
  if (item.private === true) {
    const prowlarrOnly = item.privacy_by === "prowlarr";
    return (
      <ToneChip
        tone="warn"
        icon={IconLock}
        size={size}
        label={prowlarrOnly ? "Private · Prowlarr" : "Private"}
        title={
          item.privacy_by === "both"
            ? "Private — confirmed by qBittorrent and Prowlarr."
            : prowlarrOnly
              ? "Protected as private — Prowlarr lists this tracker as private."
              : "Private — flagged by qBittorrent."
        }
      />
    );
  }
  if (item.private === false) {
    return (
      <ToneChip tone="info" icon={IconWorld} size={size} label="Public" title="Public torrent." />
    );
  }
  return (
    <ToneChip
      tone="warn"
      icon={IconQuestionMark}
      size={size}
      label="Unknown"
      title="Tracker privacy is unknown, so it is treated as private."
      className="border-dashed"
    />
  );
}

const STATUS_TONE: Record<QbitStatus, Tone> = {
  seeding: "ok",
  downloading: "brand",
  checking: "info",
  stopped: "muted",
  problem: "crit",
  other: "muted",
};

const STATUS_ICON = {
  seeding: IconArrowUp,
  downloading: IconArrowDown,
  checking: IconRefresh,
  stopped: IconPlayerStop,
  problem: IconAlertTriangle,
  other: IconCircleDashed,
} as const;

export function StatusChip({
  torrent,
  size = "sm",
}: {
  torrent: Pick<QbitTorrent, "status" | "status_words"> & {
    client_state?: string;
    up_speed?: number;
    down_speed?: number;
  };
  size?: "default" | "sm";
}) {
  const label = statusLabel(torrent);
  const idle =
    torrent.status === "seeding" && (torrent.up_speed ?? 0) === 0 && label.includes("idle");
  return (
    <ToneChip
      tone={idle ? "muted" : STATUS_TONE[torrent.status]}
      icon={STATUS_ICON[torrent.status]}
      label={label}
      size={size}
      className={
        idle ? "border-emerald-500/20 bg-emerald-500/[0.06] text-emerald-300/80" : undefined
      }
      title={torrent.client_state ? `qBittorrent state: ${torrent.client_state}` : undefined}
    />
  );
}

export function CrossMark({
  torrent,
  className,
}: {
  torrent: Pick<QbitTorrent, "same_count" | "links_count">;
  className?: string;
}) {
  const words = crossWords(torrent);
  if (!words) return null;
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded-full border border-violet-400/35 bg-violet-500/12 px-2 py-0.5 text-[10.5px] font-semibold whitespace-nowrap text-violet-200",
        className
      )}
      title={crossHint(torrent)}
    >
      <IconCopy className="size-3 shrink-0" />
      {words}
    </span>
  );
}

export function LibraryMark({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 text-[10.5px] font-semibold whitespace-nowrap text-emerald-300/90",
        className
      )}
      title="Files are linked into your media library."
    >
      <IconFolderCheck className="size-3 shrink-0" />
      In library
    </span>
  );
}

export function ForcedMark({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded-full border border-amber-400/35 bg-amber-400/12 px-2 py-0.5 text-[10.5px] font-semibold whitespace-nowrap text-amber-300",
        className
      )}
      title="Force-started — bypasses qBittorrent queue and seeding limits."
    >
      <IconBolt className="size-3 shrink-0" />
      Forced
    </span>
  );
}

/**
 * The control that was pressed. "Stop forcing" sends the same `start` as the
 * Start button, so the action alone does not say where the spinner belongs.
 */
type Control = "toggle" | "force" | "reannounce";

const FAILED: Record<QbitAction, string> = {
  stop: "qBittorrent did not stop it.",
  start: "qBittorrent did not start it.",
  "force-start": "qBittorrent did not force it to start.",
  reannounce: "qBittorrent did not reannounce to its trackers.",
};

/**
 * Compact row-level actions: one-click Start/Stop icon button plus an overflow
 * menu for Force start, Reannounce, Inspect, and Delete. Keeps list rows clean
 * and scannable while keeping every action one or two clicks away.
 */
export function TorrentRowActions({
  torrent,
  onInspect,
  onDelete,
  className,
}: {
  torrent: QbitTorrent;
  onInspect: () => void;
  onDelete: (torrent: QbitTorrent) => void;
  className?: string;
}) {
  const act = useQbitAct();
  const [stopping, setStopping] = useState(false);
  const [pressed, setPressed] = useState<Control>("toggle");
  const stopped = isStoppedState(torrent);
  const busy = act.isPending ? pressed : null;
  const guarded = torrent.private !== false;

  const run = async (action: QbitAction, control: Control) => {
    setPressed(control);
    try {
      sayDone(await act.mutateAsync({ hash: torrent.hash, action }));
    } catch (failure) {
      toast.error(errorText(failure, FAILED[action]));
    }
  };

  return (
    <div
      className={cn("flex shrink-0 items-center justify-end gap-1.5", className)}
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      <Button
        size="icon-sm"
        variant="ghost"
        className="size-7 text-muted-foreground hover:bg-muted/70 hover:text-foreground max-lg:size-9"
        onClick={() =>
          stopped ? run("start", "toggle") : guarded ? setStopping(true) : run("stop", "toggle")
        }
        disabled={act.isPending}
        title={stopped ? "Start torrent" : "Stop torrent"}
        aria-label={stopped ? `Start ${torrent.name}` : `Stop ${torrent.name}`}
      >
        {busy === "toggle" ? (
          <IconLoader2 className="size-3.5 animate-spin" />
        ) : stopped ? (
          <IconPlayerPlay className="size-3.5" />
        ) : (
          <IconPlayerStop className="size-3.5" />
        )}
      </Button>

      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            size="icon-sm"
            variant="ghost"
            className="size-7 text-muted-foreground hover:bg-muted/70 hover:text-foreground max-lg:size-9"
            disabled={act.isPending}
            title="More actions"
            aria-label={`More actions for ${torrent.name}`}
          >
            {busy === "force" || busy === "reannounce" ? (
              <IconLoader2 className="size-3.5 animate-spin" />
            ) : (
              <IconDots className="size-4" />
            )}
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-52">
          <DropdownMenuItem onClick={onInspect}>
            <IconEye className="size-3.5" />
            View details
          </DropdownMenuItem>
          {torrent.forced ? (
            <DropdownMenuItem onClick={() => run("start", "force")}>
              <IconBolt className="size-3.5" />
              Stop forcing
            </DropdownMenuItem>
          ) : (
            <DropdownMenuItem onClick={() => run("force-start", "force")}>
              <IconBolt className="size-3.5" />
              Force start
            </DropdownMenuItem>
          )}
          <DropdownMenuItem onClick={() => run("reannounce", "reannounce")}>
            <IconBroadcast className="size-3.5" />
            Reannounce trackers
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          {torrent.lock ? (
            <DropdownMenuItem disabled className="text-xs text-amber-300/80">
              <IconLock className="size-3.5 shrink-0" />
              <span className="truncate">{LOCK_WORDS[torrent.lock]}</span>
            </DropdownMenuItem>
          ) : (
            <DropdownMenuItem variant="destructive" onClick={() => onDelete(torrent)}>
              <IconTrash className="size-3.5" />
              Delete torrent…
            </DropdownMenuItem>
          )}
        </DropdownMenuContent>
      </DropdownMenu>

      <ConfirmDialog
        open={stopping}
        onOpenChange={setStopping}
        title="Stop private torrent?"
        description={
          <>
            <span className="font-medium [overflow-wrap:anywhere] text-foreground">
              {torrent.name}
            </span>{" "}
            will stop seeding until started again. Private trackers track seed time. No files are
            touched.
          </>
        }
        confirmLabel="Stop torrent"
        destructive={false}
        onConfirm={() => run("stop", "toggle")}
      />
    </div>
  );
}

/**
 * Full labeled action bar used inside the torrent detail drawer footer.
 */
export function TorrentActions({
  torrent,
  onDelete,
  className,
}: {
  torrent: QbitTorrent;
  onDelete: (torrent: QbitTorrent) => void;
  className?: string;
}) {
  const act = useQbitAct();
  const [stopping, setStopping] = useState(false);
  const [pressed, setPressed] = useState<Control>("toggle");
  const stopped = isStoppedState(torrent);
  const busy = act.isPending ? pressed : null;
  const guarded = torrent.private !== false;

  const run = async (action: QbitAction, control: Control) => {
    setPressed(control);
    try {
      sayDone(await act.mutateAsync({ hash: torrent.hash, action }));
    } catch (failure) {
      toast.error(errorText(failure, FAILED[action]));
    }
  };

  const spin = (control: Control, Glyph: typeof IconRefresh) =>
    busy === control ? (
      <IconLoader2 className="size-3.5 animate-spin" />
    ) : (
      <Glyph className="size-3.5" />
    );

  return (
    <div className={cn("flex flex-wrap items-center gap-2", className)}>
      {stopped ? (
        <Button
          size="sm"
          variant="outline"
          className="max-sm:h-9"
          onClick={() => run("start", "toggle")}
          disabled={act.isPending}
        >
          {spin("toggle", IconPlayerPlay)}
          Start
        </Button>
      ) : (
        <Button
          size="sm"
          variant="outline"
          className="max-sm:h-9"
          onClick={() => (guarded ? setStopping(true) : run("stop", "toggle"))}
          disabled={act.isPending}
        >
          {spin("toggle", IconPlayerStop)}
          Stop
        </Button>
      )}
      {torrent.forced ? (
        <Button
          size="sm"
          variant="outline"
          className="max-sm:h-9"
          onClick={() => run("start", "force")}
          disabled={act.isPending}
          title="Return to normal qBittorrent queue and seeding limits."
        >
          {spin("force", IconBolt)}
          Stop forcing
        </Button>
      ) : (
        <Button
          size="sm"
          variant="outline"
          className="max-sm:h-9"
          onClick={() => run("force-start", "force")}
          disabled={act.isPending}
          title="Start immediately, ignoring qBittorrent queue and seeding limits."
        >
          {spin("force", IconBolt)}
          Force start
        </Button>
      )}
      <Button
        size="sm"
        variant="outline"
        className="max-sm:h-9"
        onClick={() => run("reannounce", "reannounce")}
        disabled={act.isPending}
        title="Ask all trackers for fresh peers now."
      >
        {spin("reannounce", IconBroadcast)}
        Reannounce
      </Button>
      {!torrent.lock && (
        <Button
          size="sm"
          variant="ghost"
          className="ml-auto text-rose-300 hover:bg-rose-500/10 hover:text-rose-200 max-sm:h-9"
          onClick={() => onDelete(torrent)}
          disabled={act.isPending}
        >
          <IconTrash className="size-3.5" />
          Delete
        </Button>
      )}

      <ConfirmDialog
        open={stopping}
        onOpenChange={setStopping}
        title="Stop private torrent?"
        description={
          <>
            <span className="font-medium [overflow-wrap:anywhere] text-foreground">
              {torrent.name}
            </span>{" "}
            will stop seeding until started again. Private trackers track seed time. No files are
            touched.
          </>
        }
        confirmLabel="Stop torrent"
        destructive={false}
        onConfirm={() => run("stop", "toggle")}
      />
    </div>
  );
}
