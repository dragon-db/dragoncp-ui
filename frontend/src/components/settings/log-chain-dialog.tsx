import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { POP } from "@/components/backups/pop-class";
import { useLogChain, type ChainEntry } from "@/hooks/useConfig";
import { errorText } from "@/lib/api-error";
import { stamp } from "@/lib/time";
import { cn } from "@/lib/utils";

const OUTCOME: Record<ChainEntry["outcome"], { word: string; dot: string; text: string }> = {
  ok: { word: "", dot: "bg-emerald-400", text: "" },
  failed: { word: "Failed", dot: "bg-rose-400", text: "text-rose-300" },
  skipped: { word: "Not done", dot: "bg-muted-foreground/60", text: "text-muted-foreground" },
};

/** The whole story of one job, from what asked for it to the last message. */
export function LogChainDialog({ job, onClose }: { job: string | null; onClose: () => void }) {
  const chain = useLogChain(job);
  const entries = chain.data?.entries ?? [];
  return (
    <Dialog open={!!job} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={cn(POP, "sm:max-w-2xl")}>
        <DialogHeader className="shrink-0 border-b border-border px-5 py-4 pr-12">
          <DialogTitle>What happened, step by step</DialogTitle>
          <DialogDescription className="font-mono text-[13px] break-all">{job}</DialogDescription>
        </DialogHeader>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          {chain.isLoading ? (
            <p className="text-[15px] text-muted-foreground">Looking it up…</p>
          ) : chain.isError ? (
            <p className="text-[15px] text-rose-300">
              {errorText(chain.error, "Could not read the records. Close this and try again.")}
            </p>
          ) : entries.length === 0 ? (
            <p className="text-[15px] text-pretty text-muted-foreground">
              Nothing was recorded for this job. It may have only log lines: search the log for its
              id.
            </p>
          ) : (
            <ol className="space-y-4">
              {entries.map((entry, index) => {
                const outcome = OUTCOME[entry.outcome] ?? OUTCOME.ok;
                return (
                  <li key={index} className="flex gap-3">
                    <span
                      aria-hidden
                      className={cn("mt-2 size-2 shrink-0 rounded-full", outcome.dot)}
                    />
                    <div className="min-w-0">
                      <p className="flex flex-wrap gap-x-2 text-[13px] text-muted-foreground">
                        <span className="tabular-nums">{stamp(entry.at, { seconds: true })}</span>
                        <span className="font-medium text-foreground/90">{entry.tag}</span>
                        {outcome.word && <span className={outcome.text}>{outcome.word}</span>}
                      </p>
                      <p className="text-[15px] break-words text-foreground">{entry.message}</p>
                      {entry.reason && (
                        <p className={cn("text-[14px] break-words", outcome.text)}>
                          {entry.reason}
                        </p>
                      )}
                    </div>
                  </li>
                );
              })}
            </ol>
          )}
          {chain.data?.cut && (
            <p className="pt-4 text-[13px] text-muted-foreground">
              Only the first {entries.length} steps are shown.
            </p>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
