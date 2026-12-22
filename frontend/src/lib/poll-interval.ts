/** How often the list of active transfers is asked for while something can change. */
export const ACTIVE_POLL_MS = 5000;
/** And while nothing is active and live updates are connected. */
export const IDLE_POLL_MS = 15000;

/**
 * How long to wait before asking for the active transfers again.
 *
 * The list is on every page (sidebar, top bar, phone bar), so its poll runs
 * all the time. While nothing is active and the live connection is up, a new
 * transfer announces itself over that connection and the list is fetched at
 * once, so the poll is only a floor and can be slow. Quick as soon as there
 * is something to follow, or when live updates are off and the poll is all
 * there is. An answer that has not arrived yet counts as "something may be
 * running".
 */
export function activeTransfersPollMs(
  activeCount: number | undefined,
  liveConnected: boolean
): number {
  if (!liveConnected) return ACTIVE_POLL_MS;
  if (activeCount === undefined || activeCount > 0) return ACTIVE_POLL_MS;
  return IDLE_POLL_MS;
}
