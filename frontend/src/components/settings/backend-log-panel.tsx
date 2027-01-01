import { useState } from "react";
import { toast } from "sonner";
import {
  useBackendLogs,
  useDownloadBackendLogs,
  type BackendLogLevel,
  type LogDownload,
  type LogEntry,
} from "@/hooks/useConfig";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { SectionCard } from "@/components/layout/section-card";
import { LogChainDialog } from "./log-chain-dialog";
import { LogLine } from "./log-line";
import { TAP_SM } from "./settings-model";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import { IconDownload, IconRefresh, IconSearch } from "@tabler/icons-react";
import { dateTime, stamp } from "@/lib/time";

const LEVELS: BackendLogLevel[] = ["ERROR", "WARNING", "INFO", "DEBUG", "ALL"];

/** What each choice shows, as the server filters it (`telemetry/log_files.py`). */
const LEVEL_LABEL: Record<BackendLogLevel, string> = {
  ERROR: "Errors",
  WARNING: "Warnings and errors",
  INFO: "What was done",
  DEBUG: "Small details",
  ALL: "Everything",
};

const DOWNLOADS: Array<{ what: LogDownload; label: string }> = [
  { what: "report", label: "Report for an AI, last 7 days" },
  { what: "people", label: "Log, easy to read" },
  { what: "programs", label: "Log, with every detail" },
];

const EVERY_PART = "all";

/**
 * Oldest first, as the server sends them. The key is the time, the place in the code, the
 * sentence and a number for lines that are the same in all three. A new line gets the next
 * number, so an open line stays open when it comes. The list is shown newest first.
 */
function withKeys(entries: LogEntry[]) {
  const seen = new Map<string, number>();
  return entries.map((entry) => {
    const same = `${entry.at}|${entry.source}|${entry.message}`;
    const number = seen.get(same) ?? 0;
    seen.set(same, number + 1);
    return { key: `${same}|${number}`, entry };
  });
}

export function BackendLogPanel() {
  const [level, setLevel] = useState<BackendLogLevel>("ERROR");
  const [service, setService] = useState(EVERY_PART);
  const [search, setSearch] = useState("");
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [job, setJob] = useState<string | null>(null);
  const settledSearch = useDebouncedValue(search.trim());
  const logsQuery = useBackendLogs({
    level,
    service: service === EVERY_PART ? "" : service,
    search: settledSearch,
    autoRefresh: autoRefresh && !job,
  });
  const download = useDownloadBackendLogs();

  const data = logsQuery.data;
  const services = data?.services ?? [];
  const groups = [...new Set(services.map((item) => item.group))];
  const entries = withKeys(data?.entries ?? []).reverse();

  const runDownload = async (what: LogDownload) => {
    try {
      toast.success(`Downloaded ${await download.mutateAsync(what)}`);
    } catch {
      toast.error("The download did not work. Try again.");
    }
  };

  return (
    <SectionCard
      label="Log"
      description="What each part of DragonCP did, newest first. Tap a line for everything it knows."
      actions={
        <>
          <Button
            variant="outline"
            size="sm"
            className={TAP_SM}
            onClick={() => logsQuery.refetch()}
            disabled={logsQuery.isFetching}
          >
            <IconRefresh className={cn("size-4", logsQuery.isFetching && "animate-spin")} />
            Refresh
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm" className={TAP_SM} disabled={download.isPending}>
                <IconDownload className="size-4" />
                {download.isPending ? "Preparing…" : "Download"}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-auto min-w-56">
              {DOWNLOADS.map((item) => (
                <DropdownMenuItem
                  key={item.what}
                  className="max-sm:min-h-11"
                  onClick={() => runDownload(item.what)}
                >
                  {item.label}
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        </>
      }
      toolbar={
        <>
          <Select
            items={LEVELS.map((item) => ({ value: item, label: LEVEL_LABEL[item] }))}
            value={level}
            onValueChange={(value) => setLevel(value as BackendLogLevel)}
          >
            <SelectTrigger className={cn("w-44 max-sm:flex-1", TAP_SM)} aria-label="Which lines">
              <SelectValue />
            </SelectTrigger>
            <SelectContent align="start">
              {LEVELS.map((item) => (
                <SelectItem key={item} value={item}>
                  {LEVEL_LABEL[item]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            items={[
              { value: EVERY_PART, label: "Every part" },
              ...services.map((item) => ({ value: item.id, label: item.tag })),
            ]}
            value={service}
            onValueChange={(value) => setService(String(value ?? EVERY_PART))}
          >
            <SelectTrigger className={cn("w-52 max-sm:flex-1", TAP_SM)} aria-label="Which part">
              <SelectValue />
            </SelectTrigger>
            <SelectContent align="start">
              <SelectItem value={EVERY_PART}>Every part</SelectItem>
              {groups.map((group) => (
                <SelectGroup key={group}>
                  <SelectLabel>{group}</SelectLabel>
                  {services
                    .filter((item) => item.group === group)
                    .map((item) => (
                      <SelectItem key={item.id} value={item.id}>
                        {item.tag}
                      </SelectItem>
                    ))}
                </SelectGroup>
              ))}
            </SelectContent>
          </Select>
          <div className="relative order-last w-full sm:order-none sm:w-auto sm:min-w-56 sm:flex-1">
            <IconSearch className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search the log"
              aria-label="Search the log"
              className="pl-9 max-sm:h-11"
            />
          </div>
          <label className="flex min-h-11 items-center gap-2 text-[13px] text-muted-foreground sm:min-h-9">
            <Switch checked={autoRefresh} onCheckedChange={setAutoRefresh} />
            Keep refreshing
          </label>
        </>
      }
    >
      <p className="px-4 pt-2.5 text-[13px] text-muted-foreground">
        {entries.length} line{entries.length === 1 ? "" : "s"}
        {data?.looked_back_to && `, looked back to ${stamp(data.looked_back_to)}`}
        {data?.last_modified && `. Last written ${dateTime(data.last_modified)}`}
      </p>
      <div className="m-3 mt-2 h-[480px] overflow-y-auto rounded-lg border border-border bg-black/20">
        {logsQuery.isError ? (
          <p className="p-3 text-[15px] text-rose-300">
            Could not read the log. Press Refresh to try again.
          </p>
        ) : logsQuery.isLoading ? (
          <p className="p-3 text-[15px] text-muted-foreground">Reading the log…</p>
        ) : entries.length ? (
          <ul>
            {entries.map(({ key, entry }) => (
              <LogLine key={key} entry={entry} onOpenJob={setJob} />
            ))}
          </ul>
        ) : (
          <p className="p-3 text-[15px] text-pretty text-muted-foreground">
            {search.trim() || service !== EVERY_PART
              ? "Nothing found. Clear the search, or pick another part or level."
              : level === "ERROR"
                ? "No errors. Pick another level to see more."
                : "Nothing here yet. Pick another level to see more."}
          </p>
        )}
      </div>
      <LogChainDialog job={job} onClose={() => setJob(null)} />
    </SectionCard>
  );
}
