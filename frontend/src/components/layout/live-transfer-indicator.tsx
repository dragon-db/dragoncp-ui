import { useEffect, useId, useRef } from "react";
import { Link, useNavigate } from "@tanstack/react-router";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { useLiveTransferActivity } from "@/hooks/useLiveTransferActivity";
import { useSyncCatalogue } from "@/hooks/useSync";
import { usePauseTransfer, useResumeTransfer } from "@/hooks/useTransfers";
import {
  compactNavbarReadout,
  moreItemsSummary,
  type LiveActivityItem,
  type LivePhase,
  type LiveTone,
} from "@/lib/live-transfer-activity";
import { formatEta, formatSizePair, formatSpeed } from "@/lib/transfer-progress";
import { TransportBadge } from "@/components/transfers/transfer-bits";
import { StageStrip } from "@/components/pipeline/pipeline-bits";
import { Button } from "@/components/ui/button";
import { useSidebar } from "@/components/ui/sidebar";
import {
  IconArrowRight,
  IconChevronRight,
  IconClock,
  IconFlask,
  IconHandStop,
  IconLoader2,
  IconPlayerPause,
  IconPlayerPlay,
  IconTransfer,
  IconX,
} from "@tabler/icons-react";

const RING_RADIUS = 8;
const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS;

function PhaseGlyph({ phase, className }: { phase: LivePhase; className?: string }) {
  switch (phase) {
    case "transferring":
      return <IconTransfer className={className} stroke={2.2} />;
    case "checking":
    case "finishing":
      return <IconLoader2 className={cn(className, "animate-spin")} stroke={2.2} />;
    case "paused":
      return <IconPlayerPause className={className} stroke={2.2} />;
    case "held":
      return <IconHandStop className={className} stroke={2.2} />;
    case "queued":
    case "waiting":
    default:
      return <IconClock className={className} stroke={2.2} />;
  }
}

function phaseChipClasses(item: LiveActivityItem): string {
  return item.isWorking ? "bg-brand/20 text-brand-foreground" : "bg-amber-500/15 text-amber-300";
}

function ProgressRing({
  percent,
  tone,
  phase,
}: {
  percent: number | null;
  tone: LiveTone;
  phase: LivePhase;
}) {
  const gradientId = useId();
  const isBrand = tone === "brand";
  const isDeterminate = percent != null;
  const isIndeterminateWorking = !isDeterminate && isBrand;
  const dashOffset = isDeterminate
    ? RING_CIRCUMFERENCE * (1 - Math.max(0, Math.min(100, percent)) / 100)
    : 0;

  return (
    <span className="relative inline-flex size-[18px] shrink-0 items-center justify-center sm:size-5">
      <svg
        viewBox="0 0 20 20"
        aria-hidden="true"
        className={cn(
          "size-[18px] sm:size-5",
          isIndeterminateWorking && "animate-spin [animation-duration:1.4s]"
        )}
      >
        <defs>
          <linearGradient id={gradientId} x1="0%" y1="0%" x2="100%" y2="100%">
            <stop offset="0%" stopColor="var(--brand-deep)" />
            <stop offset="55%" stopColor="var(--brand-hover)" />
            <stop offset="100%" stopColor="var(--brand-accent)" />
          </linearGradient>
        </defs>
        <circle
          cx="10"
          cy="10"
          r={RING_RADIUS}
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          className="text-white/15"
        />
        {isDeterminate ? (
          <circle
            cx="10"
            cy="10"
            r={RING_RADIUS}
            fill="none"
            stroke={isBrand ? `url(#${gradientId})` : "#f59e0b"}
            strokeWidth="2"
            strokeLinecap="round"
            strokeDasharray={RING_CIRCUMFERENCE}
            strokeDashoffset={dashOffset}
            transform="rotate(-90 10 10)"
            className="transition-[stroke-dashoffset] duration-500 ease-out"
          />
        ) : isIndeterminateWorking ? (
          <circle
            cx="10"
            cy="10"
            r={RING_RADIUS}
            fill="none"
            stroke={`url(#${gradientId})`}
            strokeWidth="2"
            strokeLinecap="round"
            strokeDasharray={`${RING_CIRCUMFERENCE * 0.3} ${RING_CIRCUMFERENCE * 0.7}`}
          />
        ) : (
          <circle
            cx="10"
            cy="10"
            r={RING_RADIUS}
            fill="none"
            stroke="rgba(245, 158, 11, 0.55)"
            strokeWidth="1.75"
            strokeDasharray="3 3"
          />
        )}
      </svg>
      <PhaseGlyph
        phase={phase}
        className={cn(
          "absolute size-2.5 sm:size-[11px]",
          isBrand ? "text-brand-foreground" : "text-amber-300"
        )}
      />
    </span>
  );
}

function PanelProgressBar({
  percent,
  status,
  className,
}: {
  percent: number;
  status: string;
  className?: string;
}) {
  const queued = status === "queued" || status === "pending";
  return (
    <div className={cn("h-[3px] overflow-hidden rounded-full bg-white/10", className)}>
      <div
        className={cn(
          "h-full rounded-full transition-[width] duration-500 ease-out",
          status === "running" && "bg-brand-gradient-x",
          status === "paused" && "bg-amber-400/80",
          queued && "bg-white/30"
        )}
        style={{ width: `${queued ? 0 : percent}%` }}
      />
    </div>
  );
}

function SheetItemRow({
  item,
  busy,
  onSelect,
  onPause,
  onResume,
}: {
  item: LiveActivityItem;
  busy: boolean;
  onSelect: (item: LiveActivityItem) => void;
  onPause: (transferId: string) => void;
  onResume: (transferId: string) => void;
}) {
  const catalogue = useSyncCatalogue();
  const isCopying = item.phase === "transferring";
  const isPaused = item.phase === "paused";
  const showTransferBar = isCopying || isPaused;

  const size = formatSizePair(item.bytesTransferred, item.totalBytes);
  const eta = isCopying ? formatEta(item.etaSeconds) : null;
  const speed = isCopying && item.speedBps ? formatSpeed(item.speedBps) : null;
  const facts = [
    speed,
    eta ? `ETA ${eta}` : null,
    size ? `${size.value} ${size.unit}` : null,
    isCopying && item.transfer?.status === "pending" ? "Starting…" : null,
    isPaused ? "Paused" : null,
  ].filter(Boolean) as string[];

  const canPause = item.transfer?.status === "running";
  const canResume = item.transfer?.status === "paused";

  return (
    <div className="flex items-center gap-2.5 px-4 py-3 transition-colors hover:bg-white/[0.04]">
      <button
        type="button"
        onClick={() => onSelect(item)}
        className="flex min-w-0 flex-1 flex-col gap-1.5 text-left outline-none focus-visible:text-brand-foreground"
      >
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-[13px] font-semibold text-foreground">{item.title}</span>
          {item.seasonName && (
            <span className="truncate font-mono text-[11px] text-white/50">{item.seasonName}</span>
          )}
          <span
            className={cn(
              "ml-auto inline-flex shrink-0 items-center rounded-full px-2 py-0.5 text-[9.5px] font-semibold tracking-wide uppercase",
              phaseChipClasses(item)
            )}
          >
            {item.phaseLabel}
          </span>
        </div>

        {showTransferBar ? (
          <>
            <div className="flex items-center gap-2.5">
              <PanelProgressBar
                percent={item.percent ?? 0}
                status={item.transfer?.status ?? (isPaused ? "paused" : "running")}
                className="flex-1"
              />
              <span className="w-8 shrink-0 text-right font-mono text-[11px] font-medium text-white/90 tabular-nums">
                {item.percent != null ? `${item.percent}%` : "-"}
              </span>
            </div>
            {(facts.length > 0 || item.transport || item.isSimulation) && (
              <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 font-mono text-[10.5px] text-white/55 tabular-nums">
                {item.transport && (
                  <TransportBadge transport={item.transport} className="font-sans" />
                )}
                {item.isSimulation && (
                  <span className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1.5 py-0.5 font-sans text-[9.5px] font-semibold tracking-wide text-amber-300 uppercase">
                    <IconFlask className="size-2.5" />
                    Sim
                  </span>
                )}
                {facts.map((fact, index) => (
                  <span key={`${fact}-${index}`} className="flex items-center gap-1.5">
                    {fact}
                    {index < facts.length - 1 && <span className="opacity-40">·</span>}
                  </span>
                ))}
              </div>
            )}
          </>
        ) : (
          <>
            <div className="flex items-center gap-2">
              {item.stages ? (
                <StageStrip
                  stages={item.stages}
                  defs={catalogue.data?.stages}
                  className="w-28 shrink-0"
                />
              ) : null}
              {item.stageLabel && (
                <span className="truncate font-mono text-[10.5px] text-white/55">
                  {item.stageLabel}
                </span>
              )}
              {item.isSimulation && (
                <span className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1.5 py-0.5 text-[9.5px] font-semibold tracking-wide text-amber-300 uppercase">
                  <IconFlask className="size-2.5" />
                  Sim
                </span>
              )}
            </div>
            {item.summary && (
              <p className="line-clamp-2 text-[11.5px] leading-snug text-white/60">
                {item.summary}
              </p>
            )}
          </>
        )}
      </button>

      {(canPause || canResume) && item.transferId && (
        <div className="flex shrink-0 items-center">
          {canPause && (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              disabled={busy}
              onClick={() => onPause(item.transferId!)}
              title="Pause transfer"
              className="size-8 rounded-lg text-white/55 hover:bg-white/[0.08] hover:text-white"
            >
              <IconPlayerPause className="size-4" />
              <span className="sr-only">Pause transfer</span>
            </Button>
          )}
          {canResume && (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              disabled={busy}
              onClick={() => onResume(item.transferId!)}
              title="Resume transfer"
              className="size-8 rounded-lg text-brand-hover hover:bg-brand/20 hover:text-brand-foreground"
            >
              <IconPlayerPlay className="size-4" />
              <span className="sr-only">Resume transfer</span>
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * Top-navigation transfer progress pill shown on BOTH desktop and mobile:
 * circular progress ring + clean transfer icon + live progress readout (`42%`,
 * `42% · 2`, `Waiting`, `Paused`, etc.).
 */
export function NavbarTransferTrigger({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  const summary = useLiveTransferActivity();

  if (!summary.hasActivity || !summary.primaryItem) return null;

  const isBrand = summary.primaryTone === "brand";
  const readout = compactNavbarReadout(summary);
  const triggerTitle = [
    `${summary.total} transfer${summary.total === 1 ? "" : "s"} in progress`,
    readout,
    summary.totalSpeedBps > 0 ? formatSpeed(summary.totalSpeedBps) : null,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={open}
      aria-haspopup="dialog"
      aria-label={triggerTitle}
      title={triggerTitle}
      data-live-transfer-trigger
      className={cn(
        "relative inline-flex h-[26px] shrink-0 items-center gap-1 rounded-full border pr-2 pl-1 transition-colors outline-none sm:h-7 sm:gap-1.5 sm:pr-2.5 sm:pl-1.5",
        isBrand
          ? cn(
              "border-brand/40 bg-brand/12 text-brand-foreground hover:bg-brand/20",
              open && "bg-brand/22"
            )
          : cn(
              "border-amber-500/40 bg-amber-500/12 text-amber-300 hover:bg-amber-500/20",
              open && "bg-amber-500/22"
            ),
        "focus-visible:ring-2 focus-visible:ring-ring/60"
      )}
    >
      <ProgressRing
        percent={summary.overallPercent}
        tone={summary.primaryTone}
        phase={summary.primaryItem.phase}
      />
      <span className="font-mono text-[10.5px] leading-none font-semibold tabular-nums sm:text-[11px]">
        {readout}
      </span>
    </button>
  );
}

/**
 * Attached live-transfers sheet anchored directly to the bottom border of
 * `AppNavbar`:
 * - Mobile (`< md`): spans full viewport width right from the navbar's bottom
 *   line over a dim scrim so it stands out distinctly from page content.
 * - Desktop (`>= md`): docks cleanly flush to the navbar's bottom border and
 *   the inset panel's right border (zero floating overlap across hairlines).
 *
 * Uses a lifted neutral graphite surface (`#252528`) with deeper `#1c1c1f`
 * header/footer bands and crisp hairline dividers, separating cleanly from
 * DragonCP's `#141414` background and `#1e1e1e` cards without tint clashing.
 */
export function NavbarTransferSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const panelRef = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  const summary = useLiveTransferActivity();
  const pauseMutation = usePauseTransfer();
  const resumeMutation = useResumeTransfer();

  // Auto-close when everything finishes so an empty panel is never stranded.
  useEffect(() => {
    if (open && !summary.hasActivity) {
      onClose();
    }
  }, [open, summary.hasActivity, onClose]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target) return;
      if (panelRef.current?.contains(target)) return;
      if (target.closest("[data-live-transfer-trigger]")) return;
      onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("pointerdown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("pointerdown", onPointerDown);
    };
  }, [open, onClose]);

  if (!open || !summary.hasActivity || !summary.primaryItem) return null;

  const isBrand = summary.primaryTone === "brand";
  const busy = pauseMutation.isPending || resumeMutation.isPending;

  const handleSelect = (item: LiveActivityItem) => {
    onClose();
    if (item.runId && !item.transferId) {
      navigate({ to: "/transfers", search: { sync: item.runId } });
    } else {
      navigate({ to: "/transfers", search: { sync: undefined } });
    }
  };

  const handlePause = async (transferId: string) => {
    try {
      await pauseMutation.mutateAsync(transferId);
      toast.success("Transfer paused");
    } catch {
      toast.error("Could not pause the transfer");
    }
  };

  const handleResume = async (transferId: string) => {
    try {
      const result = await resumeMutation.mutateAsync(transferId);
      toast.success(result?.message ?? "Transfer resumed");
    } catch {
      toast.error("Could not resume the transfer");
    }
  };

  return (
    <>
      {/* Mobile-only scrim starting flush at the navbar bottom line (clipped inside SidebarInset).
          Desktop relies on the panel's elevated surface + click-outside listener without dimming the page. */}
      <div
        aria-hidden="true"
        onClick={onClose}
        className="absolute inset-x-0 top-full z-30 h-dvh animate-in bg-black/65 backdrop-blur-[2px] duration-150 fade-in-0 md:hidden"
      />

      {/* Attached sheet: full-width on mobile, docked flush to top-right borders on desktop */}
      <div
        ref={panelRef}
        role="dialog"
        aria-label="Live transfers"
        className={cn(
          "animate-in duration-150 fade-in-0 slide-in-from-top-1",
          "absolute top-full right-0 z-40 flex flex-col overflow-hidden",
          "max-md:inset-x-0 max-md:rounded-b-2xl max-md:border-b max-md:border-white/15",
          "md:w-[25rem] md:rounded-bl-xl md:border-b md:border-l md:border-white/15",
          "bg-[#252528]/96 text-foreground backdrop-blur-2xl",
          "shadow-[0_24px_54px_-12px_rgba(0,0,0,0.92),inset_0_1px_0_rgba(255,255,255,0.08)]"
        )}
      >
        {/* Header */}
        <div className="flex items-center justify-between gap-2 border-b border-white/10 bg-[#1c1c1f]/90 px-4 py-3">
          <div className="flex min-w-0 items-center gap-2">
            <IconTransfer
              className={cn("size-4 shrink-0", isBrand ? "text-brand-hover" : "text-amber-400")}
            />
            <span className="font-display text-sm font-semibold text-foreground">
              Live transfers
            </span>
            <span
              className={cn(
                "rounded-full px-1.5 font-mono text-[10px] leading-4 font-semibold tabular-nums",
                isBrand ? "bg-brand/20 text-brand-foreground" : "bg-amber-500/15 text-amber-300"
              )}
            >
              {summary.total}
            </span>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {summary.totalSpeedBps > 0 ? (
              <span className="font-mono text-xs font-semibold text-brand-foreground tabular-nums">
                {formatSpeed(summary.totalSpeedBps)}
              </span>
            ) : (
              <span
                className={cn(
                  "font-mono text-[11px]",
                  isBrand ? "text-brand-foreground" : "text-amber-300"
                )}
              >
                {summary.primaryItem.phaseLabel}
              </span>
            )}
            <button
              type="button"
              onClick={onClose}
              aria-label="Close live transfers"
              className="inline-flex size-6 items-center justify-center rounded-md text-white/50 transition-colors hover:bg-white/[0.08] hover:text-white"
            >
              <IconX className="size-3.5" />
            </button>
          </div>
        </div>

        {/* Scrollable live items across all stages */}
        <div className="max-h-[min(62dvh,380px)] divide-y divide-white/[0.08] overflow-y-auto">
          {summary.items.map((item) => (
            <SheetItemRow
              key={item.id}
              item={item}
              busy={busy}
              onSelect={handleSelect}
              onPause={handlePause}
              onResume={handleResume}
            />
          ))}
        </div>

        {/* Footer */}
        <Link
          to="/transfers"
          search={{ sync: undefined }}
          onClick={onClose}
          className="flex items-center justify-between border-t border-white/10 bg-[#1c1c1f]/90 px-4 py-2.5 text-xs font-medium text-white/75 transition-colors hover:bg-white/[0.07] hover:text-white"
        >
          <span>Open Transfers</span>
          <IconArrowRight className="size-3.5" />
        </Link>
      </div>
    </>
  );
}

/**
 * Desktop-only frosted-glass transfer progress card pinned in `SidebarFooter`
 * above the user session row. Omitted on mobile (where the top navbar pill
 * and attached full-width sheet handle live transfer visibility).
 */
export function SidebarTransferDock({ onNavigate }: { onNavigate?: () => void }) {
  const { isMobile } = useSidebar();
  const summary = useLiveTransferActivity();
  const catalogue = useSyncCatalogue();

  if (isMobile || !summary.hasActivity || !summary.primaryItem) return null;

  const primary = summary.primaryItem;
  const isBrand = summary.primaryTone === "brand";
  const showTransferBar = primary.phase === "transferring" || primary.phase === "paused";
  const moreText = moreItemsSummary(summary);
  const eta = primary.phase === "transferring" ? formatEta(primary.etaSeconds) : null;
  const speed =
    primary.phase === "transferring" && primary.speedBps ? formatSpeed(primary.speedBps) : null;
  const size = formatSizePair(primary.bytesTransferred, primary.totalBytes);

  const targetSearch =
    summary.total === 1 && primary.runId && !primary.transferId
      ? { sync: primary.runId }
      : { sync: undefined };

  return (
    <Link
      to="/transfers"
      search={targetSearch}
      onClick={onNavigate}
      className={cn(
        "group hidden rounded-xl p-3 transition-colors md:block",
        "bg-white/[0.045] backdrop-blur-xl hover:bg-white/[0.075]",
        "ring-1 ring-white/[0.08] ring-inset",
        "shadow-[inset_0_1px_0_rgba(255,255,255,0.09),0_10px_28px_-14px_rgba(0,0,0,0.65)]"
      )}
    >
      {/* Row 1: calm phase label + percentage or count */}
      <div className="flex items-center justify-between gap-2">
        <span
          className={cn(
            "truncate text-[11px] font-medium",
            isBrand ? "text-white/65" : "text-amber-300/85"
          )}
        >
          {primary.phaseLabel}
        </span>
        {summary.overallPercent != null ? (
          <span
            className={cn(
              "shrink-0 font-mono text-[11.5px] font-medium tabular-nums",
              isBrand ? "text-white/90" : "text-amber-300"
            )}
          >
            {summary.overallPercent}%
          </span>
        ) : (
          <span className="shrink-0 font-mono text-[10.5px] text-white/50 tabular-nums">
            {summary.total}
          </span>
        )}
      </div>

      {/* Row 2: primary item title and optional season (no em dash) */}
      <div className="mt-1 flex min-w-0 items-baseline gap-1.5">
        <span className="truncate text-[12.5px] font-medium text-foreground">{primary.title}</span>
        {primary.seasonName && (
          <span className="shrink-0 font-mono text-[10.5px] text-white/45">
            {primary.seasonName}
          </span>
        )}
      </div>

      {/* Row 3: sleek progress bar or 9-stage strip */}
      {showTransferBar ? (
        <>
          <PanelProgressBar
            percent={primary.percent ?? 0}
            status={primary.transfer?.status ?? (primary.phase === "paused" ? "paused" : "running")}
            className="mt-2.5"
          />
          <div className="mt-2 flex items-center justify-between gap-2 font-mono text-[10.5px] text-white/45 tabular-nums">
            <span className="truncate">
              {speed ?? (primary.phase === "paused" ? "Paused" : "Starting…")}
            </span>
            <span className="shrink-0">
              {eta ? eta : size ? `${size.value} ${size.unit}` : null}
            </span>
          </div>
        </>
      ) : (
        <>
          {primary.stages && (
            <StageStrip stages={primary.stages} defs={catalogue.data?.stages} className="mt-2.5" />
          )}
          <div className="mt-2 flex items-center justify-between gap-1 font-mono text-[10.5px] text-white/45">
            <span className="truncate">{primary.stageLabel ?? primary.phaseLabel}</span>
            {!moreText && (
              <IconChevronRight className="size-3 shrink-0 opacity-40 transition-transform group-hover:translate-x-0.5 group-hover:opacity-90" />
            )}
          </div>
        </>
      )}

      {/* Row 4: overflow summary when multiple items are live */}
      {moreText && (
        <div className="mt-2.5 flex items-center justify-between gap-1 border-t border-white/[0.07] pt-2 font-mono text-[10.5px] text-white/45">
          <span className="truncate">{moreText}</span>
          <IconChevronRight className="size-3 shrink-0 opacity-40 transition-transform group-hover:translate-x-0.5 group-hover:opacity-90" />
        </div>
      )}
    </Link>
  );
}
