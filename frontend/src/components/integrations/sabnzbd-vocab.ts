import { toast } from "sonner";
import type { SabDone } from "@/lib/sabnzbd-types";

/** SABnzbd writes "208.5 G", counted in 1024s; "0" means nothing. */
export function sabSize(text: string | undefined): string {
  const value = (text ?? "").trim();
  if (!value || /^0(\.0+)?\s*B?$/i.test(value)) return "";
  return /[KMGTP]$/i.test(value) ? `${value}iB` : value;
}

/** Say what a change did. On a test instance nothing was sent, and it says so. */
export function sayDone(done: SabDone) {
  if (done.rehearsal) toast.info(done.message);
  else toast.success(done.message);
}
