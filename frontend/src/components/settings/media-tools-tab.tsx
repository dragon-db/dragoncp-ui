import { useEffect, useRef } from "react";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconCircleCheck,
  IconCircleDashed,
  IconCircleX,
  IconLoader2,
  IconRefresh,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { SectionCard } from "@/components/layout/section-card";
import { useMediaTools, useMediaToolsCheck } from "@/hooks/useMediaTools";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { formatDuration } from "@/lib/media-details";
import { clockText } from "@/lib/pipeline";
import { cn } from "@/lib/utils";
import type {
  MediaInfo,
  MediaRead,
  MediaSample,
  MediaTool,
  MediaToolsSide,
  MediaToolsSideStatus,
  MediaToolsState,
} from "@/lib/media-tools-types";
import { SettingList, SettingRow, ToneIcon } from "./settings-bits";
import { TAP_BUTTON, TONE_CHIP, type Tone } from "./settings-model";

/**
 * Media tools: which of MKVToolNix, ffprobe and MediaInfo each server has,
 * and proof that they read the library — one real file per library, read with
 * every tool found. The ground work for collecting track metadata after a sync
 * and, later, editing tracks on the media server (TASK-029).
 *
 * The remote server is only ever read. Its check runs over the browse session
 * and only starts by itself when that session is already open.
 */

const STATE: Record<MediaToolsState, { tone: Tone; icon: typeof IconCircleCheck; title: string }> =
  {
    ready: { tone: "ok", icon: IconCircleCheck, title: "Reads your media" },
    limited: { tone: "warn", icon: IconAlertTriangle, title: "Reads your media, with gaps" },
    not_ready: { tone: "crit", icon: IconCircleX, title: "Cannot read your media" },
    unavailable: { tone: "warn", icon: IconAlertTriangle, title: "Could not check" },
    not_checked: { tone: "muted", icon: IconCircleDashed, title: "Not checked yet" },
  };

const SIDE_TEXT: Record<MediaToolsSide, string> = {
  local:
    "This machine, where DragonCP runs and files land. Tracks are read here, and edited here in a later phase.",
  remote:
    "Read only: DragonCP reads what a file holds and never edits anything on the remote server.",
};

function Chip({ tone, children }: { tone: Tone; children: React.ReactNode }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 font-mono text-[11.5px] leading-none whitespace-nowrap",
        TONE_CHIP[tone]
      )}
    >
      {children}
    </span>
  );
}

/** "1 video · 2 audio · 4 subtitles · 23:40 · 8 attachments · 5 chapters" */
function infoLine(info: MediaInfo): string {
  const parts = [
    `${info.counts.video} video`,
    `${info.counts.audio} audio`,
    `${info.counts.subtitles} subtitle${info.counts.subtitles === 1 ? "" : "s"}`,
  ];
  const length = formatDuration(info.duration_seconds);
  if (length) parts.push(length);
  if (info.attachments)
    parts.push(`${info.attachments} attachment${info.attachments === 1 ? "" : "s"}`);
  if (info.chapters) parts.push(`${info.chapters} chapter${info.chapters === 1 ? "" : "s"}`);
  return parts.join(" · ");
}

function ToolRow({ tool }: { tool: MediaTool }) {
  const tone: Tone =
    tool.state === "ok" ? "ok" : tool.state === "broken" || tool.required ? "crit" : "muted";
  const detail = [tool.purpose, tool.note, tool.error].filter(Boolean).join(" ");
  return (
    <SettingRow
      label={
        <span className="flex flex-wrap items-baseline gap-x-2">
          <span className="font-mono">{tool.name}</span>
          <span className="text-[11.5px] font-normal text-muted-foreground">{tool.family}</span>
          {tool.role === "write" && (
            <span className="text-[11.5px] font-normal text-muted-foreground">
              · edits in place
            </span>
          )}
        </span>
      }
      description={
        <>
          {detail}
          {tool.state === "missing" && (
            <span className="mt-1 block font-mono text-[11.5px] text-foreground/80">
              {tool.install}
            </span>
          )}
        </>
      }
    >
      <Chip tone={tone}>
        {tool.state === "ok"
          ? tool.version
            ? `v${tool.version}`
            : "Installed"
          : tool.state === "broken"
            ? "Not working"
            : "Not installed"}
      </Chip>
    </SettingRow>
  );
}

function ReadChip({ read }: { read: MediaRead }) {
  return (
    <Chip tone={read.ok ? "ok" : "crit"}>
      {read.ok ? <IconCircleCheck className="size-3" /> : <IconCircleX className="size-3" />}
      {read.tool}
      {read.seconds !== null && <span className="opacity-75">{read.seconds.toFixed(2)} s</span>}
    </Chip>
  );
}

function SampleRow({ sample, side }: { sample: MediaSample; side: MediaToolsSide }) {
  const first = sample.reads.find((read) => read.ok && read.info);
  const failed = sample.reads.filter((read) => !read.ok);
  return (
    <SettingRow
      stack
      label={sample.label}
      description={
        sample.file ? (
          <span className="block font-mono text-[11.5px] break-all text-muted-foreground">
            {sample.file}
            {sample.size !== null && <> · {formatBytes(sample.size)}</>}
          </span>
        ) : (
          sample.problem
        )
      }
    >
      {sample.file && (
        <div className="space-y-1.5">
          {sample.reads.length > 0 ? (
            <div className="flex flex-wrap gap-1.5">
              {sample.reads.map((read) => (
                <ReadChip key={read.tool} read={read} />
              ))}
            </div>
          ) : (
            <p className="text-[12.5px] text-muted-foreground">No reader is installed to try it.</p>
          )}
          {first?.info && (
            <p className="text-[12.5px] text-foreground/85">{infoLine(first.info)}</p>
          )}
          {failed.map((read) => (
            <p key={read.tool} className="text-[12.5px] text-rose-300">
              {read.tool}: {read.error}
            </p>
          ))}
          {side === "local" && sample.writable === false && (
            <p className="text-[12.5px] text-amber-300">
              DragonCP cannot write to this file, so track edits would fail here.
            </p>
          )}
          {side === "local" && (sample.links ?? 1) > 1 && (
            <p className="text-[12.5px] text-muted-foreground">
              A backup shares this file's data (hard link): an edit in place would change the backup
              too.
            </p>
          )}
        </div>
      )}
    </SettingRow>
  );
}

function SideCard({
  status,
  side,
}: {
  status: MediaToolsSideStatus | undefined;
  side: MediaToolsSide;
}) {
  const check = useMediaToolsCheck();
  const autoRan = useRef(false);

  // Nothing checked since DragonCP started: check once by ourselves. On the
  // remote server only over a session that is already open — a page view is
  // never a reason to log in.
  useEffect(() => {
    if (!status || autoRan.current || status.checking || status.state !== "not_checked") return;
    if (side === "remote" && !status.session?.connected) return;
    autoRan.current = true;
    check.mutate({ side, auto: true });
  }, [status, side, check]);

  const busy = check.isPending || Boolean(status?.checking);
  const state = STATE[status?.state ?? "not_checked"];

  const runCheck = async () => {
    try {
      const result = await check.mutateAsync({ side });
      if (result.throttled) {
        toast.info(
          `Checked moments ago; the next check is allowed at ${clockText(result.next_check_at ?? null)}.`
        );
      } else if (result.state === "ready") {
        toast.success(`${result.label}: every tool works`);
      }
    } catch (error) {
      toast.error(errorText(error, "The check failed"));
    }
  };

  const notConnected =
    side === "remote" && status?.state === "not_checked" && !status.session?.connected;
  const summary = notConnected
    ? "Not connected to the remote server. Check connects with the saved login, following the same spacing rules as Explore."
    : status?.summary;
  const readers = status?.tools.filter((tool) => tool.role !== "helper") ?? [];
  const helpers = status?.helpers ?? [];

  return (
    <SectionCard
      label={status?.label ?? (side === "local" ? "Media server" : "Remote server")}
      description={SIDE_TEXT[side]}
    >
      <div className="flex flex-col gap-3 px-4 py-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex min-w-0 items-start gap-3">
          <ToneIcon icon={state.icon} tone={state.tone} size="lg" />
          <div className="min-w-0">
            <p className="font-display text-[15px] font-semibold text-foreground">
              {busy ? "Checking…" : state.title}
            </p>
            {summary && (
              <p className="mt-0.5 max-w-prose text-[12.5px] text-pretty text-muted-foreground">
                {summary}
              </p>
            )}
            {status?.checked_at && (
              <p className="mt-0.5 text-[12px] text-muted-foreground/80">
                Checked at {clockText(status.checked_at)}
              </p>
            )}
          </div>
        </div>
        <Button
          variant="outline"
          className={TAP_BUTTON}
          onClick={runCheck}
          disabled={busy || !status}
        >
          {busy ? (
            <IconLoader2 className="size-4 animate-spin" />
          ) : (
            <IconRefresh className="size-4" />
          )}
          {status?.checked_at ? "Check again" : "Check"}
        </Button>
      </div>

      {readers.length > 0 && (
        <div className="border-t border-border/70">
          <SettingList>
            {readers.map((tool) => (
              <ToolRow key={tool.name} tool={tool} />
            ))}
          </SettingList>
        </div>
      )}

      {helpers.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border/70 px-4 py-3 text-[12.5px] text-muted-foreground">
          <span className="mr-1">Low priority and time limits:</span>
          {helpers.map((helper) => (
            <Chip key={helper.name} tone={helper.state === "ok" ? "ok" : "muted"}>
              {helper.name}
            </Chip>
          ))}
        </div>
      )}

      {(status?.samples.length ?? 0) > 0 && (
        <div className="border-t border-border/70">
          <p className="px-4 pt-3 font-mono text-[10px] font-semibold tracking-[0.14em] text-muted-foreground uppercase">
            Tried on your media
          </p>
          <SettingList>
            {status!.samples.map((sample) => (
              <SampleRow key={sample.library} sample={sample} side={side} />
            ))}
          </SettingList>
        </div>
      )}
    </SectionCard>
  );
}

export function MediaToolsTab() {
  const query = useMediaTools();
  return (
    <div className="space-y-4">
      {query.isError && (
        <p className="rounded-xl border border-rose-500/35 bg-rose-500/8 px-4 py-3 text-[13px] text-rose-200">
          Could not load the media tools: the backend did not answer, or is older than this page.
          Restart the backend.
        </p>
      )}
      <SideCard side="local" status={query.data?.local} />
      <SideCard side="remote" status={query.data?.remote} />
    </div>
  );
}
