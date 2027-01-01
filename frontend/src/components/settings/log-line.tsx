import { useState } from "react";
import { IconChevronDown } from "@tabler/icons-react";
import type { LogEntry } from "@/hooks/useConfig";
import { stamp } from "@/lib/time";
import { cn } from "@/lib/utils";

/** The page's status vocabulary: rose broken, amber attention, quiet otherwise. */
const LEVEL: Record<LogEntry["level"], { word: string; tone: string }> = {
  CRITICAL: { word: "Error", tone: "text-rose-300" },
  ERROR: { word: "Error", tone: "text-rose-300" },
  WARNING: { word: "Warning", tone: "text-amber-300" },
  INFO: { word: "", tone: "text-foreground" },
  DEBUG: { word: "Detail", tone: "text-muted-foreground" },
};

/** One line: who spoke and what they said. A tap shows everything it knows. */
export function LogLine({
  entry,
  onOpenJob,
}: {
  entry: LogEntry;
  onOpenJob: (job: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const level = LEVEL[entry.level] ?? LEVEL.INFO;
  const job = entry.trace ?? entry.job;
  return (
    <li className="border-b border-border/60 last:border-b-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex min-h-11 w-full items-start gap-2 px-3 py-2 text-left hover:bg-white/[0.03]"
      >
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-x-2 text-[13px] text-muted-foreground">
            <span className="tabular-nums">{stamp(entry.at, { seconds: true })}</span>
            <span className="rounded-md border border-border bg-white/[0.04] px-1.5 font-medium text-foreground/90">
              {entry.tag}
            </span>
            {level.word && <span className={cn("font-medium", level.tone)}>{level.word}</span>}
          </span>
          <span
            className={cn(
              "mt-0.5 block text-[14px] break-words whitespace-pre-wrap",
              level.tone,
              !open && "line-clamp-3"
            )}
          >
            {entry.message}
          </span>
        </span>
        <IconChevronDown
          aria-hidden
          className={cn("mt-1 size-4 shrink-0 text-muted-foreground", open && "rotate-180")}
        />
      </button>
      {open && (
        <div className="space-y-2 px-3 pb-3 text-[13px] text-muted-foreground">
          {job && (
            <button
              type="button"
              onClick={() => onOpenJob(job)}
              className="min-h-11 rounded-md border border-primary/40 px-3 font-medium text-primary hover:bg-primary/10 sm:min-h-8"
            >
              Show the whole story
            </button>
          )}
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 font-mono">
            {(
              [
                ["job", entry.job],
                ["event", entry.event],
                ["outcome", entry.outcome],
                ["written by", entry.source],
                ...Object.entries(entry.facts ?? {}),
              ] as Array<[string, unknown]>
            )
              .filter(([, value]) => value !== undefined && value !== null && value !== "")
              .map(([name, value], index) => (
                // By place: a job's facts can hold a "job" of their own.
                <div key={index} className="contents">
                  <dt>{name}</dt>
                  <dd className="break-words text-foreground/90">
                    {typeof value === "object" ? JSON.stringify(value) : String(value)}
                  </dd>
                </div>
              ))}
          </dl>
          {entry.error?.trace && (
            <pre className="max-h-80 overflow-auto rounded-md border border-border bg-black/30 p-2 font-mono whitespace-pre-wrap">
              {entry.error.trace}
            </pre>
          )}
        </div>
      )}
    </li>
  );
}
