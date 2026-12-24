/**
 * The shape of every pop-up on the Backups side: a centred window from `sm`
 * up, a sheet rising from the bottom edge on a phone. Details open in one of
 * these, never in a panel at the side.
 */
export const POP =
  "flex max-h-[88vh] flex-col gap-0 overflow-hidden p-0 max-sm:top-auto max-sm:bottom-0 max-sm:max-w-full max-sm:translate-y-0 max-sm:rounded-b-none";

/** The footer of such a pop-up. `DialogContent` has no padding here to undo. */
export const POP_FOOT = "mx-0 mb-0 gap-2 border-t border-border/70 px-5 py-3.5";

/** The small capital line above a block. */
export const EYEBROW = "font-mono text-[9.5px] tracking-[0.14em] text-muted-foreground uppercase";
