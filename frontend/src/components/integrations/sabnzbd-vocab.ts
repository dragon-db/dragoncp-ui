import { toast } from "sonner";
import type { SabDone } from "@/lib/sabnzbd-types";

/** SABnzbd writes "208.5 G", counted in 1024s; "0" means nothing. */
export function sabSize(text: string | undefined): string {
  const value = (text ?? "").trim();
  if (!value || /^0(\.0+)?\s*B?$/i.test(value)) return "";
  return /[KMGTP]$/i.test(value) ? `${value}iB` : value;
}

/**
 * Say what a change did. On a test instance nothing was sent, and it says so.
 * When part of it did not happen, it is a warning that names what and why.
 */
export function sayDone(done: SabDone) {
  const failed = done.failed ?? [];
  if (failed.length) {
    const lines = failed.slice(0, 3).map((row) => `${row.name}: ${row.why}`);
    if (failed.length > lines.length) lines.push(`and ${failed.length - lines.length} more`);
    toast.warning(done.message, {
      description: lines.join("\n"),
      descriptionClassName: "whitespace-pre-line [overflow-wrap:anywhere]",
      duration: 12_000,
    });
  } else if (done.rehearsal) toast.info(done.message);
  else toast.success(done.message);
}
