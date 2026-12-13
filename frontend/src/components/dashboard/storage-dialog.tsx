import { RemoteBreakdown } from "@/components/dashboard/remote-breakdown";
import { useState, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { toast } from "sonner";
import { useQueryClient } from "@tanstack/react-query";
import { IconCloud, IconDatabase, IconPlus, IconRefresh, IconX } from "@tabler/icons-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { useUpdateSettings } from "@/hooks/useConfig";
import { useRestartDiskApi, useStorageCheck } from "@/hooks/useStorage";
import { errorText } from "@/lib/api-error";
import { cn } from "@/lib/utils";
import {
  diskSeverity,
  sevBarFill,
  sevText,
  formatSize,
  formatAgo,
  sourceText,
  fullInText,
  dayText,
} from "@/components/dashboard/disk-utils";
import type { StorageDisk, StorageOverview } from "@/lib/storage-types";

function Section({ label, children }: { label: string; children: ReactNode }) {
  return (
    <section className="border-b border-border px-5 py-4 last:border-b-0">
      <h3 className="mb-3 font-display text-[11px] font-semibold tracking-[0.12em] text-foreground/70 uppercase">
        {label}
      </h3>
      {children}
    </section>
  );
}

function StateChip({ disk }: { disk: StorageDisk }) {
  const map: Record<string, [string, string]> = {
    live: ["Live", "border-emerald-500/30 bg-emerald-500/12 text-emerald-300"],
    stale: ["Last known", "border-amber-500/30 bg-amber-500/12 text-amber-300"],
    unreadable: ["Can't be read", "border-rose-500/30 bg-rose-500/12 text-rose-300"],
    pending: ["Waiting", "border-border bg-black/25 text-muted-foreground"],
  };
  const [text, tone] = map[disk.state] ?? map.pending;
  return (
    <span className={cn("rounded-full border px-2 py-0.5 text-[10.5px] font-medium", tone)}>
      {text}
    </span>
  );
}

function DiskRow({
  disk,
  overview,
  onMute,
  saving,
}: {
  disk: StorageDisk;
  overview: StorageOverview;
  onMute: (muted: boolean) => void;
  saving: boolean;
}) {
  const sev = diskSeverity(disk.percent, overview.warning_percent, overview.critical_percent);
  const Icon = disk.kind === "remote" ? IconCloud : IconDatabase;
  const known = disk.percent != null;
  const change = disk.change_24h_bytes;
  const facts = [
    known ? `${formatSize(disk.used_bytes)} used of ${formatSize(disk.total_bytes)}` : null,
    known ? `${formatSize(disk.free_bytes)} free` : null,
    change != null && change !== 0 ? `${change > 0 ? "+" : ""}${formatSize(change)} in 24 h` : null,
    fullInText(disk.full_in_days) || null,
  ].filter(Boolean);
  const where = [
    sourceText(disk),
    disk.read_at ? `read ${formatAgo(disk.age_seconds)}` : null,
    disk.kind === "local" ? disk.mount_point || disk.path : null,
    disk.kind === "local" ? disk.device : null,
  ].filter(Boolean);

  return (
    <div className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-2">
        <Icon className="size-4 shrink-0 text-muted-foreground" />
        <span className="text-sm font-semibold text-foreground">{disk.label}</span>
        <StateChip disk={disk} />
        <span className="flex-1" />
        <span className={cn("font-mono text-sm font-medium", sevText[sev])}>
          {known ? `${disk.percent}%` : "—"}
        </span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-black/25">
        <div
          className={cn("h-full rounded-full", sevBarFill[sev])}
          style={{ width: `${Math.min(100, Math.max(0, disk.percent ?? 0))}%` }}
        />
      </div>
      {facts.length > 0 && <p className="text-xs text-foreground/85">{facts.join(" · ")}</p>}
      {where.length > 0 && (
        <p className="font-mono text-[10.5px] break-all text-muted-foreground">
          {where.join(" · ")}
        </p>
      )}
      {disk.error && <p className="text-xs text-rose-300">The last reading failed: {disk.error}</p>}
      <label className="flex items-center gap-2 text-xs text-muted-foreground">
        <Switch
          checked={!disk.muted}
          disabled={saving || !overview.alerts_enabled}
          onCheckedChange={(checked) => onMute(!checked)}
          aria-label={`Alerts for ${disk.label}`}
        />
        {disk.muted ? "No alerts for this disk" : "Alerts on for this disk"}
      </label>
    </div>
  );
}

/**
 * Storage, in full: every disk, the remote server's traffic and disk API, and
 * the alert lines and reminder times. Where the messages go and who they ping
 * is on the Discord page, like every other message.
 */
export function StorageDialog({
  open,
  onOpenChange,
  overview,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  overview: StorageOverview;
}) {
  const queryClient = useQueryClient();
  const update = useUpdateSettings();
  const check = useStorageCheck();
  const restart = useRestartDiskApi();
  const [warning, setWarning] = useState<string | null>(null);
  const [critical, setCritical] = useState<string | null>(null);
  const [traffic, setTraffic] = useState<string | null>(null);
  const [newTime, setNewTime] = useState("");

  const save = async (values: Record<string, string | number | boolean>, done: string) => {
    try {
      await update.mutateAsync(values);
      await queryClient.invalidateQueries({ queryKey: ["storage"] });
      toast.success(done);
      return true;
    } catch (error) {
      toast.error(errorText(error, "Could not save that"));
      return false;
    }
  };

  const onCheck = async () => {
    try {
      const result = await check.mutateAsync();
      toast.success(result.message);
    } catch (error) {
      toast.error(errorText(error, "Could not start a check"));
    }
  };

  const onRestart = async () => {
    try {
      const result = await restart.mutateAsync();
      toast.success(result.message);
    } catch (error) {
      toast.error(errorText(error, "Could not restart the disk API"));
    }
  };

  const onMute = (disk: StorageDisk, muted: boolean) => {
    const keys = overview.disks.filter((d) => d.muted && d.key !== disk.key).map((d) => d.key);
    if (muted) keys.push(disk.key);
    save(
      { STORAGE_MUTED_DISKS: keys.join(",") },
      muted ? `No more alerts for ${disk.label}` : `Alerts on for ${disk.label}`
    );
  };

  const onSaveLines = async () => {
    const values: Record<string, number> = {};
    if (warning !== null) values.STORAGE_WARNING_PERCENT = Number(warning);
    if (critical !== null) values.STORAGE_CRITICAL_PERCENT = Number(critical);
    if (traffic !== null) values.STORAGE_TRAFFIC_WARNING_PERCENT = Number(traffic);
    if (await save(values, "Alert lines saved")) {
      setWarning(null);
      setCritical(null);
      setTraffic(null);
    }
  };

  const saveTimes = (times: string[], done: string) =>
    save({ STORAGE_REMINDER_TIMES: times.join(",") }, done);

  const onAddTime = async () => {
    if (!newTime || overview.reminder_times.includes(newTime)) return;
    if (await saveTimes([...overview.reminder_times, newTime], `Reminder added at ${newTime}`)) {
      setNewTime("");
    }
  };

  const linesDirty = warning !== null || critical !== null || traffic !== null;
  const api = overview.disk_api;
  const hasRemote = overview.disks.some((d) => d.kind === "remote");
  // The freshest reading's age, as the server counted it.
  const ages = overview.disks.map((d) => d.age_seconds).filter((age) => age != null);
  const lastCheck = ages.length ? formatAgo(Math.min(...(ages as number[]))) : "";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* Centred on a computer; a sheet rising from the bottom on a phone. */}
      <DialogContent className="flex max-h-[88vh] flex-col gap-0 overflow-hidden p-0 max-sm:top-auto max-sm:bottom-0 max-sm:max-w-full max-sm:translate-y-0 max-sm:rounded-b-none sm:max-w-2xl">
        <DialogHeader className="shrink-0 border-b border-border px-5 py-4">
          <DialogTitle className="text-[15px]">Storage</DialogTitle>
          <DialogDescription className="text-[12.5px]">
            Every disk is read every 15 minutes
            {lastCheck ? `; last read ${lastCheck}` : ""}. The remote server is read through its
            disk API, and over SSH when that is down.
          </DialogDescription>
          <div className="pt-1">
            <Button
              variant="outline"
              size="sm"
              onClick={onCheck}
              disabled={check.isPending || overview.checking}
            >
              <IconRefresh className={cn("mr-1.5 size-3.5", overview.checking && "animate-spin")} />
              {overview.checking ? "Reading…" : "Read the disks now"}
            </Button>
          </div>
        </DialogHeader>

        <div className="min-h-0 flex-1 overflow-y-auto">
          <Section label="Disks">
            <div className="divide-y divide-border/70">
              {overview.disks.map((disk) => (
                <DiskRow
                  key={disk.key}
                  disk={disk}
                  overview={overview}
                  saving={update.isPending}
                  onMute={(muted) => onMute(disk, muted)}
                />
              ))}
            </div>
          </Section>

          {hasRemote && overview.remote_breakdown && (
            <Section label="Where the remote space went">
              <RemoteBreakdown breakdown={overview.remote_breakdown} detailed />
            </Section>
          )}

          {hasRemote && (api.configured || overview.traffic) && (
            <Section label="Remote server">
              <div className="flex flex-col gap-3 text-xs">
                {api.configured && (
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                    <span className="text-foreground/85">
                      Disk API:{" "}
                      {api.down_since ? (
                        <span className="text-amber-300">
                          not answering since{" "}
                          {new Date(api.down_since).toLocaleString(undefined, {
                            day: "numeric",
                            month: "short",
                            hour: "2-digit",
                            minute: "2-digit",
                          })}
                          {api.error ? ` (${api.error})` : ""}
                        </span>
                      ) : api.answered_at ? (
                        <span className="text-emerald-300">answering</span>
                      ) : (
                        <span className="text-muted-foreground">not read yet</span>
                      )}
                    </span>
                    {api.can_restart && (
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={onRestart}
                        disabled={restart.isPending}
                      >
                        {restart.isPending ? "Restarting…" : "Restart disk API"}
                      </Button>
                    )}
                  </div>
                )}
                {overview.traffic ? (
                  <p className="text-foreground/85">
                    Traffic: {overview.traffic.used_percent}% used this period
                    {overview.traffic.next_reset
                      ? `, resets ${dayText(overview.traffic.next_reset)}`
                      : ""}
                    {overview.traffic.read_at
                      ? ` · read ${formatAgo(overview.traffic.age_seconds)}`
                      : ""}
                    .
                  </p>
                ) : (
                  <p className="text-muted-foreground">
                    Traffic comes from the disk API only, and it has not answered yet.
                  </p>
                )}
              </div>
            </Section>
          )}

          <Section label="Alerts">
            <div className="flex flex-col gap-4">
              <label className="flex items-center gap-2.5 text-sm text-foreground">
                <Switch
                  checked={overview.alerts_enabled}
                  disabled={update.isPending}
                  onCheckedChange={(checked) =>
                    save(
                      { STORAGE_ALERTS_ENABLED: checked },
                      checked ? "Storage alerts on" : "Storage alerts off"
                    )
                  }
                  aria-label="Storage alerts"
                />
                Send storage alerts
              </label>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                {(
                  [
                    ["Warning line (%)", warning, setWarning, overview.warning_percent, 50, 98],
                    [
                      "Critical line (%)",
                      critical,
                      setCritical,
                      overview.critical_percent,
                      51,
                      100,
                    ],
                    [
                      "Traffic warning (%)",
                      traffic,
                      setTraffic,
                      overview.traffic_warning_percent,
                      50,
                      100,
                    ],
                  ] as const
                ).map(([label, value, setter, saved, min, max]) => (
                  <label
                    key={label}
                    className="flex flex-col gap-1.5 text-xs text-muted-foreground"
                  >
                    {label}
                    <Input
                      type="number"
                      inputMode="numeric"
                      min={min}
                      max={max}
                      value={value ?? String(saved)}
                      onChange={(event) => setter(event.target.value)}
                      disabled={!overview.alerts_enabled}
                    />
                  </label>
                ))}
              </div>
              {linesDirty && (
                <div>
                  <Button size="sm" onClick={onSaveLines} disabled={update.isPending}>
                    {update.isPending ? "Saving…" : "Save lines"}
                  </Button>
                </div>
              )}

              <div className="flex flex-col gap-2">
                <span className="text-xs text-muted-foreground">
                  Reminder times{overview.time_zone ? ` (${overview.time_zone})` : ""}, each day
                  while a disk is at or above the warning line
                </span>
                <div className="flex flex-wrap items-center gap-2">
                  {overview.reminder_times.length === 0 && (
                    <span className="text-xs text-amber-300">No reminders are set.</span>
                  )}
                  {overview.reminder_times.map((time) => (
                    <span
                      key={time}
                      className="inline-flex items-center gap-1 rounded-full border border-border bg-black/25 py-0.5 pr-1 pl-2.5 font-mono text-xs text-foreground"
                    >
                      {time}
                      <button
                        type="button"
                        className="rounded-full p-0.5 text-muted-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                        aria-label={`Remove the ${time} reminder`}
                        disabled={update.isPending}
                        onClick={() =>
                          saveTimes(
                            overview.reminder_times.filter((t) => t !== time),
                            `Reminder at ${time} removed`
                          )
                        }
                      >
                        <IconX className="size-3" />
                      </button>
                    </span>
                  ))}
                  <Input
                    type="time"
                    value={newTime}
                    onChange={(event) => setNewTime(event.target.value)}
                    className="w-28"
                    aria-label="New reminder time"
                  />
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={onAddTime}
                    disabled={!newTime || update.isPending || overview.reminder_times.length >= 6}
                  >
                    <IconPlus className="mr-1 size-3.5" />
                    Add
                  </Button>
                </div>
              </div>

              <p className="text-xs text-pretty text-muted-foreground">
                A disk crossing a line is announced at once. These messages always ping. Which
                channel they go to and who is pinged is set on the{" "}
                <Link
                  to="/integrations/$connector"
                  params={{ connector: "discord" }}
                  className="text-brand-hover underline-offset-2 hover:underline"
                >
                  Discord page
                </Link>
                , under Routing.
              </p>
            </div>
          </Section>
        </div>
      </DialogContent>
    </Dialog>
  );
}
