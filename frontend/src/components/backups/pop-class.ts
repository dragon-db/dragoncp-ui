/**
 * Shared chrome tokens for Backups pop-ups and section labels.
 *
 * Pop-ups centre on desktop and rise from the bottom edge on phones — details
 * always open in a pop-up, never in a side panel or drawer.
 */
export const POP =
  "flex max-h-[90dvh] flex-col gap-0 overflow-hidden bg-card p-0 text-sm max-sm:top-auto max-sm:bottom-0 max-sm:max-w-full max-sm:translate-y-0 max-sm:rounded-b-none";

/** The footer of such a pop-up. Horizontal row on phones too so buttons don't eat half the screen. */
export const POP_FOOT =
  "mx-0 mb-0 shrink-0 gap-2 border-t border-border bg-sidebar/80 px-5 py-3.5 max-sm:flex-row max-sm:flex-wrap max-sm:items-center max-sm:px-4 max-sm:py-3";

/** Readable uppercase section label — never smaller than 11px. */
export const EYEBROW =
  "font-mono text-[11px] font-semibold tracking-[0.1em] text-foreground-2 uppercase";
