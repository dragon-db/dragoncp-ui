import type { ComponentType } from "react";
import {
  IconAlertTriangle,
  IconChevronRight,
  IconCircleCheck,
  IconCopyCheck,
  IconHelpCircle,
  IconPinFilled,
} from "@tabler/icons-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { formatBytes } from "@/lib/explore-format";
import { dateTime } from "@/lib/time";
import { cn } from "@/lib/utils";
import {
  LIBRARY_LABELS,
  type IndexVersion,
  type LinkGroup,
  type VersionLink,
} from "@/lib/backup-types";

const GROUP_LOOK: Record<
  LinkGroup,
  { icon: ComponentType<{ className?: string }>; badge: string; text: string }
> = {
  ok: {
    icon: IconCircleCheck,
    badge: "border-transparent px-0 text-foreground-2 [&>svg]:text-emerald-400",
    text: "text-emerald-400",
  },
  review: {
    icon: IconAlertTriangle,
    badge: "border-amber-500/40 bg-amber-500/15 px-2.5 text-amber-300",
    text: "text-amber-400",
  },
  reclaim: {
    icon: IconCopyCheck,
    badge: "border-sky-500/40 bg-sky-500/12 px-2.5 text-sky-300",
    text: "text-sky-300",
  },
  unknown: {
    icon: IconHelpCircle,
    badge: "border-border bg-elevated px-2.5 text-foreground-2",
    text: "text-foreground-2",
  },
};

/** The mark of one group on its own, for a card's heading or a note. */
export function LinkIcon({ group, className }: { group: LinkGroup; className?: string }) {
  const look = GROUP_LOOK[group] ?? GROUP_LOOK.unknown;
  return <look.icon className={cn("flex-none", look.text, className)} />;
}

/** Whether a version can go back, in the server's words. */
export function LinkBadge({
  link,
  hint = false,
  className,
}: {
  link: Pick<VersionLink, "group" | "label" | "explain">;
  hint?: boolean;
  className?: string;
}) {
  const look = GROUP_LOOK[link.group] ?? GROUP_LOOK.unknown;
  const classes = cn(
    "inline-flex max-w-full items-center gap-1.5 rounded-md border py-0.5 text-left text-[13px] leading-snug font-medium",
    look.badge,
    className
  );
  const body = (
    <>
      <look.icon className="size-4 flex-none" />
      <span className="min-w-0">{link.label}</span>
    </>
  );
  if (!hint) return <span className={classes}>{body}</span>;
  return (
    <Tooltip>
      <TooltipTrigger render={<span />} className={classes}>
        {body}
      </TooltipTrigger>
      <TooltipContent>{link.explain}</TooltipContent>
    </Tooltip>
  );
}

function mainFile(version: IndexVersion): string | null {
  return (version.files.find((file) => file.is_media) ?? version.files[0])?.name ?? null;
}

function shortName(version: IndexVersion): string {
  if (version.kind === "extras") return "Artwork and info files";
  const prefix = `${version.title} — `;
  return version.title && version.display.startsWith(prefix)
    ? version.display.slice(prefix.length)
    : version.display;
}

/**
 * One kept version as a readable row on Index and Review.
 */
export function VersionLine({
  version,
  onOpen,
  underTitle = false,
}: {
  version: IndexVersion;
  onOpen: (version: IndexVersion) => void;
  underTitle?: boolean;
}) {
  const file = mainFile(version);
  return (
    <button
      type="button"
      onClick={() => onOpen(version)}
      className={cn(
        "grid w-full min-w-0 grid-cols-[minmax(0,1fr)_auto_1.25rem] items-center gap-x-3.5 gap-y-1.5 px-4 py-3 text-left transition-colors hover:bg-elevated/60 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset",
        underTitle
          ? "lg:grid-cols-[minmax(0,1fr)_13rem_18rem_5.5rem_1.25rem]"
          : "lg:grid-cols-[minmax(0,1fr)_13.5rem_5.5rem_1.25rem]"
      )}
    >
      <span className="min-w-0">
        <span className="block text-[14.5px] font-semibold break-words text-foreground">
          {underTitle ? shortName(version) : version.display}
          {version.pinned && (
            <IconPinFilled className="ml-2 inline size-3.5 text-brand-hover" aria-label="Pinned" />
          )}
        </span>
        {file && (
          <span
            title={file}
            className="mt-0.5 hidden truncate font-mono text-[12.5px] text-foreground-2 lg:block"
          >
            {file}
          </span>
        )}
      </span>

      <span className="self-start pt-0.5 text-right font-mono text-[13px] font-medium whitespace-nowrap text-foreground-2 tabular-nums lg:order-3 lg:self-center lg:pt-0">
        {formatBytes(version.total_size)}
      </span>
      <IconChevronRight className="size-4 self-start text-muted-foreground lg:order-4 lg:self-center" />

      {file && (
        <span
          title={file}
          className="col-span-3 block truncate font-mono text-[12.5px] text-foreground-2 lg:hidden"
        >
          {file}
        </span>
      )}

      <span className="col-span-3 flex flex-wrap items-center gap-x-2 text-[13px] text-foreground-2 lg:order-1 lg:col-span-1 lg:flex-col lg:items-start">
        <span className="tabular-nums">
          {!underTitle && version.library && (
            <span className="lg:hidden">{LIBRARY_LABELS[version.library]} · </span>
          )}
          {dateTime(version.captured_at, { year: "auto" }) || "—"}
        </span>
        <span aria-hidden className="opacity-45 lg:hidden">
          ·
        </span>
        <span className="text-muted-foreground">{version.reason_label}</span>
      </span>

      {underTitle && (
        <span className="col-span-3 min-w-0 lg:order-2 lg:col-span-1">
          <LinkBadge link={version.link} hint />
        </span>
      )}
    </button>
  );
}
