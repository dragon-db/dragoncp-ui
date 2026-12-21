/** Opening a title narrows the list, so rows above it can grow as names wrap.
 * Attach this stable ref only to the active row, leaving manual scroll alone. */
export function revealRow(row: HTMLElement | null) {
  if (row?.getClientRects().length) row.scrollIntoView({ block: "nearest" });
}
