import { useState } from "react";
import { toast } from "sonner";
import {
  IconClockPlay,
  IconDeviceFloppy,
  IconFlask,
  IconInfoCircle,
  IconSettings,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { SectionCard } from "@/components/layout/section-card";
import { EYEBROW, POP, POP_FOOT } from "@/components/backups/pop-class";
import { useRetentionApply, useRetentionPreview, useSaveRetention } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { dateTime } from "@/lib/time";
import { cn } from "@/lib/utils";
import {
  RULE_LABELS,
  type PruneCandidate,
  type RetentionInput,
  type RetentionRule,
} from "@/lib/backup-types";

const GRACE_PRESETS = [
  { hours: 24, label: "1d (24h)" },
  { hours: 72, label: "3d (72h)" },
  { hours: 168, label: "7d (168h)" },
  { hours: 336, label: "14d (336h)" },
] as const;

function hoursSummary(hours: number): string {
  if (!hours) return "hours (no grace period)";
  if (hours % 24 === 0) {
    const days = hours / 24;
    return `hours (${days} day${days === 1 ? "" : "s"})`;
  }
  if (hours > 24) {
    const days = Math.floor(hours / 24);
    const rem = hours % 24;
    return `hours (${days}d ${rem}h)`;
  }
  return `hour${hours === 1 ? "" : "s"}`;
}

/** The auto-delete summary card on the Storage tab. */
export function AutoDeleteCard({
  rule,
  testMode,
  onOpen,
}: {
  rule: RetentionRule;
  testMode: boolean;
  onOpen: () => void;
}) {
  const words = rule.in_words ?? [];
  return (
    <SectionCard
      label="Auto-delete"
      description="Oldest backups are deleted first by this rule. Pinned backups and active Undo copies are never deleted."
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={onOpen}
          className="h-9 px-3 text-[13.5px] max-sm:h-11"
        >
          <IconSettings className="size-4" />
          Change or run
        </Button>
      }
    >
      <div className="space-y-3.5 p-4">
        <div className="flex flex-wrap items-center gap-2.5">
          <span
            className={cn(
              "rounded-full border px-2.5 py-0.5 text-[12px] font-bold tracking-wide uppercase",
              rule.enabled
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-border bg-elevated text-foreground-2"
            )}
          >
            {rule.enabled ? "On" : "Off"}
          </span>
          <span className="text-[14px] text-foreground-2">
            {rule.enabled
              ? rule.daily
                ? "Runs after every sync/Explore backup AND once every 24 hours."
                : "No background timer — runs only after a sync or Explore download backs up a file."
              : "Never runs automatically. You can still preview and run it by hand."}
          </span>
        </div>
        {words.length > 0 && (
          <ul className="space-y-2 rounded-xl border border-border/80 bg-well/40 px-4 py-3.5 text-[14px]">
            {words.map((line) => (
              <li key={line} className="flex items-start gap-2.5 text-pretty text-foreground/90">
                <span
                  aria-hidden
                  className="mt-[9px] size-1.5 flex-none rounded-full bg-brand-hover"
                />
                <span>{line}</span>
              </li>
            ))}
          </ul>
        )}
        {testMode && (
          <p className="flex items-center gap-2 text-[13px] text-amber-300">
            <IconFlask className="size-4 flex-none text-amber-400" />
            Test mode is on: auto-delete does not run, and “Run now” removes nothing.
          </p>
        )}
      </div>
    </SectionCard>
  );
}

type NumberKey = Exclude<keyof RetentionInput, "enabled" | "daily">;

const NUMBER_KEYS: NumberKey[] = [
  "keep",
  "grace_hours",
  "keep_movies",
  "keep_shows",
  "keep_anime",
  "max_age_days",
  "extras_days",
  "unidentified_days",
  "max_gb",
];

type Draft = Record<NumberKey, string>;

function draftOf(rule: RetentionRule): Draft {
  const draft = {} as Draft;
  for (const key of NUMBER_KEYS) draft[key] = String(rule[key] ?? 0);
  return draft;
}

function numbersOf(draft: Draft, rule: RetentionRule): Record<NumberKey, number> {
  const values = {} as Record<NumberKey, number>;
  for (const key of NUMBER_KEYS) {
    const typed = Number.parseInt(draft[key], 10);
    values[key] = Number.isFinite(typed) && typed >= 0 ? typed : key === "keep" ? rule.keep : 0;
  }
  if (values.keep < 1) values.keep = rule.keep || 1;
  return values;
}

export function AutoDeletePop({
  open,
  onOpenChange,
  rule,
  testMode,
  onOpenRun,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  rule: RetentionRule;
  testMode: boolean;
  onOpenRun?: (runId: string) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className={cn(POP, "sm:max-w-2xl")}>
        {open && (
          <AutoDeleteBody
            rule={rule}
            testMode={testMode}
            onClose={() => onOpenChange(false)}
            onOpenRun={onOpenRun}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function AutoDeleteBody({
  rule,
  testMode,
  onClose,
  onOpenRun,
}: {
  rule: RetentionRule;
  testMode: boolean;
  onClose: () => void;
  onOpenRun?: (runId: string) => void;
}) {
  const [draft, setDraft] = useState<Draft>(() => draftOf(rule));
  const [enabled, setEnabled] = useState(rule.enabled);
  const [daily, setDaily] = useState(rule.daily);
  const preview = useRetentionPreview();
  const apply = useRetentionApply();
  const save = useSaveRetention();

  const values = numbersOf(draft, rule);
  const changed =
    enabled !== rule.enabled ||
    daily !== rule.daily ||
    NUMBER_KEYS.some((key) => values[key] !== (rule[key] ?? 0));

  const savable = rule.editable !== false;

  const [previewedFor, setPreviewedFor] = useState<string | null>(null);
  const signature = NUMBER_KEYS.map((key) => values[key]).join(":");
  const shown = preview.data && previewedFor === signature ? preview.data : null;
  const removable = Boolean(shown?.candidate_count) && !testMode;

  function edit(key: NumberKey, next: string) {
    setDraft((current) => ({ ...current, [key]: next.replace(/[^\d]/g, "") }));
    setPreviewedFor(null);
    preview.reset();
  }

  function look() {
    preview.mutate(values, {
      onSuccess: () => setPreviewedFor(signature),
      onError: (error: unknown) => toast.error(errorText(error, "Could not work out the list.")),
    });
  }

  function saveRule() {
    save.mutate(
      { ...values, enabled, daily },
      {
        onSuccess: (result) => toast.success(result.message),
        onError: (error: unknown) => toast.error(errorText(error, "Could not save the rule.")),
      }
    );
  }

  function runNow() {
    if (!shown) return;
    // Only what is on screen: the server removes nothing outside this list.
    const approved = shown.candidates.map((candidate) => candidate.capture_id);
    apply.mutate(
      { ...values, approved },
      {
        onSuccess: (result) => {
          const action =
            result.run_id && onOpenRun
              ? { label: "View run", onClick: () => onOpenRun(result.run_id!) }
              : undefined;
          if (result.not_previewed?.length) {
            // More match the rule now than the list showed. Stay open, so the
            // new list can be looked at before anything else is removed.
            toast.warning(result.message, { action });
            setPreviewedFor(null);
            preview.reset();
          } else if (result.deleted_count) {
            toast.success(result.message, { action });
            onClose();
          } else {
            toast.warning(result.message);
            setPreviewedFor(null);
            preview.reset();
          }
        },
        onError: (error: unknown) => toast.error(errorText(error, "Auto-delete could not run.")),
      }
    );
  }

  const field = (key: NumberKey) => ({
    value: draft[key],
    onChange: (next: string) => edit(key, next),
  });

  const keepCount = values.keep;
  const graceHours = values.grace_hours;

  return (
    <>
      <DialogHeader className="shrink-0 gap-1.5 border-b border-border bg-sidebar px-5 pt-5 pr-12 pb-4 max-sm:px-4 max-sm:pt-4 max-sm:pb-3">
        <DialogTitle className="font-display text-lg font-semibold">Auto-delete</DialogTitle>
        <DialogDescription className="text-[14px] text-pretty text-foreground-2">
          Controls which old backups are cleaned up automatically. Oldest copies are always deleted
          first; pinned backups and active Undo copies are never deleted.
        </DialogDescription>
      </DialogHeader>

      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain px-5 py-4 max-sm:px-4 max-sm:py-3.5">
        {!savable && (
          <p className="rounded-lg border border-amber-500/35 bg-amber-500/10 px-3.5 py-2.5 text-[13px] text-pretty text-amber-200">
            The rule cannot be saved from here on this instance. You can still preview what it would
            remove, and run it once with the numbers below.
          </p>
        )}

        {/* Schedule & how it runs */}
        <section className="space-y-3.5 rounded-xl border border-border/80 bg-well/40 p-4">
          <div className={EYEBROW}>When it runs</div>
          <ToggleLine
            id="auto-delete-enabled"
            label="Auto-delete is on"
            hint="Runs once right after a sync or Explore download backs up an older file. No background pinging when idle; never runs after a restore or undo."
            checked={enabled}
            onChange={setEnabled}
            disabled={!savable}
          />
          <div className="border-t border-border/60 pt-3.5">
            <ToggleLine
              id="auto-delete-daily"
              label="Also run once a day (every 24 hours)"
              hint="Adds a daily background check so age limits still clean up during weeks with no syncs. Off = only triggered by syncs/Explore backups."
              checked={daily}
              onChange={setDaily}
              disabled={!savable || !enabled}
            />
          </div>
          <div className="flex items-start gap-2.5 rounded-lg border border-border/70 bg-card/70 px-3.5 py-2.5 text-[13px] text-foreground-2">
            <IconInfoCircle className="mt-0.5 size-4 flex-none text-brand-hover" />
            <p className="text-pretty">
              {!enabled
                ? "Currently off: nothing is deleted automatically. Use “Preview matches” and “Run now” below to clean up manually."
                : daily
                  ? "Schedule: runs automatically after any sync/Explore backup, plus once every 24 hours."
                  : "Schedule: event-driven only — runs once at the end of a sync or Explore download that created a backup. Does not ping on a timer."}
            </p>
          </div>
        </section>

        {/* Core retention & grace period */}
        <section className="space-y-4 rounded-xl border border-border/80 bg-well/40 p-4">
          <div className={EYEBROW}>Core rule (oldest deleted first)</div>
          <div className="grid gap-4 sm:grid-cols-2">
            <NumberField
              id="rule-keep"
              label="Keep the newest backups"
              unit="per movie / episode"
              hint={`Example: if an episode has ${keepCount + 2} backups (v1 oldest → v${keepCount + 2} newest), the oldest ${2} (v1, v2) are deleted once past the grace period, keeping the newest ${keepCount}.`}
              {...field("keep")}
            />
            <div className="flex min-w-0 flex-col gap-1.5">
              <Label
                htmlFor="rule-grace"
                className="text-[13.5px] leading-snug font-medium text-pretty text-foreground"
              >
                Grace period (protect new backups)
              </Label>
              <div className="flex items-center gap-2">
                <Input
                  id="rule-grace"
                  inputMode="numeric"
                  value={draft.grace_hours}
                  onChange={(event) => edit("grace_hours", event.target.value)}
                  className="h-9 w-24 bg-background font-mono text-[14px] tabular-nums max-sm:h-11"
                />
                <span className="min-w-0 text-[13px] text-foreground-2">
                  {hoursSummary(graceHours)}
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5 pt-0.5">
                {GRACE_PRESETS.map((preset) => (
                  <button
                    key={preset.hours}
                    type="button"
                    onClick={() => edit("grace_hours", String(preset.hours))}
                    className={cn(
                      "min-h-8 rounded-md border px-2.5 py-1 text-[12.5px] font-medium transition-colors max-sm:min-h-10",
                      graceHours === preset.hours
                        ? "border-brand/45 bg-brand/15 text-brand-foreground"
                        : "border-border bg-card text-foreground-2 hover:bg-elevated hover:text-foreground"
                    )}
                  >
                    {preset.label}
                  </button>
                ))}
              </div>
              <p className="text-[12.5px] leading-snug text-pretty text-muted-foreground">
                No backup younger than this is ever auto-deleted by any rule below (up to 720 hours
                = 30 days).
              </p>
            </div>
          </div>
        </section>

        {/* Per-library override */}
        <section className="space-y-3 rounded-xl border border-border/80 bg-well/40 p-4">
          <div>
            <div className={EYEBROW}>Per-library keep count · 0 = use default ({keepCount})</div>
            <p className="mt-1 text-[13px] text-foreground-2">
              Override how many newest backups to keep for one library without changing the others.
            </p>
          </div>
          <div className="grid grid-cols-3 gap-3">
            <NumberField id="rule-keep-movies" label="Movies" {...field("keep_movies")} />
            <NumberField id="rule-keep-shows" label="TV Shows" {...field("keep_shows")} />
            <NumberField id="rule-keep-anime" label="Anime" {...field("keep_anime")} />
          </div>
        </section>

        {/* Optional limits */}
        <section className="space-y-3.5 rounded-xl border border-border/80 bg-well/40 p-4">
          <div>
            <div className={EYEBROW}>Optional limits · 0 = off</div>
            <p className="mt-1 text-[13px] text-foreground-2">
              Extra cleanup triggers on top of the keep count. Every limit still respects pins and
              the grace period.
            </p>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <NumberField
              id="rule-max-age"
              label="Delete any backup older than"
              unit="days"
              hint="Deletes old backups after this many days — even if it is the last backup of that file."
              {...field("max_age_days")}
            />
            <NumberField
              id="rule-max-gb"
              label="Keep total Backups size under"
              unit="GB"
              hint="When over this cap, deletes the oldest backups first — never deleting the single newest backup of a file."
              {...field("max_gb")}
            />
            <NumberField
              id="rule-extras"
              label="Delete artwork & info files after"
              unit="days"
              hint="Cleans up old backed-up posters, subtitles and NFO files."
              {...field("extras_days")}
            />
            <NumberField
              id="rule-unidentified"
              label="Delete unidentified files after"
              unit="days"
              hint="Cleans up files in Backups that could not be matched to any movie or episode."
              {...field("unidentified_days")}
            />
          </div>
        </section>

        {/* Preview */}
        <section className="space-y-2.5 rounded-xl border border-border/80 bg-well/40 p-4">
          <div className="flex flex-wrap items-center gap-2">
            <div className={EYEBROW}>What would be deleted right now</div>
            <Button
              variant="outline"
              size="sm"
              onClick={look}
              disabled={preview.isPending}
              className="ml-auto h-9 text-[13.5px] max-sm:h-11"
            >
              {preview.isPending ? "Checking…" : shown ? "Check again" : "Preview matches"}
            </Button>
          </div>
          {shown ? (
            <PreviewList
              candidates={shown.candidates}
              count={shown.candidate_count}
              size={shown.candidate_size}
              byRule={shown.by_rule}
            />
          ) : (
            <p className="text-[13px] text-pretty text-foreground-2">
              Nothing is removed until you preview the list. Uses the numbers above, saved or not.
            </p>
          )}
          {testMode && (
            <p className="flex items-start gap-2 text-[13px] text-amber-300">
              <IconFlask className="mt-0.5 size-4 flex-none text-amber-400" />
              Test mode is on, so “Run now” removes nothing. The preview list is still real.
            </p>
          )}
        </section>
      </div>

      <DialogFooter className={POP_FOOT}>
        <Button variant="ghost" onClick={onClose} className="h-9 text-[13.5px] max-sm:hidden">
          Close
        </Button>
        {savable && (
          <Button
            variant="outline"
            onClick={saveRule}
            disabled={!changed || save.isPending}
            className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
          >
            <IconDeviceFloppy className="size-4" />
            {save.isPending ? "Saving…" : "Save rule"}
          </Button>
        )}
        <Button
          variant="destructive"
          onClick={runNow}
          disabled={!removable || apply.isPending}
          title={
            testMode
              ? "Test mode: nothing would be removed"
              : shown
                ? undefined
                : "Preview matches first"
          }
          className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
        >
          <IconClockPlay className="size-4" />
          {apply.isPending
            ? "Removing…"
            : removable
              ? `Run now · remove ${shown!.candidate_count}`
              : "Run now"}
        </Button>
      </DialogFooter>
    </>
  );
}

function ToggleLine({
  id,
  label,
  hint,
  checked,
  onChange,
  disabled,
}: {
  id: string;
  label: string;
  hint: string;
  checked: boolean;
  onChange: (next: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex items-start gap-3">
      <div className="min-w-0 flex-1">
        <Label htmlFor={id} className="text-[14px] font-semibold text-foreground">
          {label}
        </Label>
        <p className="mt-0.5 text-[13px] leading-snug text-pretty text-foreground-2">{hint}</p>
      </div>
      <div className="pt-0.5">
        <Switch
          id={id}
          checked={checked}
          onCheckedChange={(next) => onChange(Boolean(next))}
          disabled={disabled}
        />
      </div>
    </div>
  );
}

function NumberField({
  id,
  label,
  unit,
  hint,
  value,
  onChange,
}: {
  id: string;
  label: string;
  unit?: string;
  hint?: string;
  value: string;
  onChange: (next: string) => void;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <Label
        htmlFor={id}
        className="text-[13.5px] leading-snug font-medium text-pretty text-foreground"
      >
        {label}
      </Label>
      <div className="flex items-center gap-2">
        <Input
          id={id}
          inputMode="numeric"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          className={cn(
            "h-9 bg-background font-mono text-[14px] tabular-nums max-sm:h-11",
            unit ? "w-24" : "w-full"
          )}
        />
        {unit && <span className="min-w-0 text-[13px] text-foreground-2">{unit}</span>}
      </div>
      {hint && (
        <p className="text-[12.5px] leading-snug text-pretty text-muted-foreground">{hint}</p>
      )}
    </div>
  );
}

const LIST_SHOWN = 60;

function PreviewList({
  candidates,
  count,
  size,
  byRule,
}: {
  candidates: PruneCandidate[];
  count: number;
  size: number;
  byRule: Record<string, { count: number; size: number }>;
}) {
  // "Run now" removes every version in the list, so every one can be seen.
  const [all, setAll] = useState(false);
  if (!count) {
    return (
      <p className="rounded-lg border border-border bg-card px-3.5 py-2.5 text-[13.5px] text-foreground">
        0 backups match this rule.
      </p>
    );
  }
  const groups = Object.entries(byRule).filter(([, tally]) => tally.count > 0);
  return (
    <div className="space-y-2.5">
      <p className="text-[14px] text-foreground">
        <span className="font-semibold">
          {count} version{count === 1 ? "" : "s"}
        </span>{" "}
        would be removed, freeing <span className="font-semibold">{formatBytes(size)}</span>.
      </p>
      {groups.length > 0 && (
        <ul className="flex flex-wrap gap-1.5">
          {groups.map(([ruleId, tally]) => (
            <li
              key={ruleId}
              className="rounded-full border border-border bg-elevated px-2.5 py-0.5 text-[12.5px] text-foreground-2"
            >
              {RULE_LABELS[ruleId] ?? ruleId} · {tally.count} · {formatBytes(tally.size)}
            </li>
          ))}
        </ul>
      )}
      <ul className="max-h-64 divide-y divide-border/60 overflow-y-auto rounded-xl border border-border bg-card">
        {(all ? candidates : candidates.slice(0, LIST_SHOWN)).map((candidate) => (
          <li key={candidate.capture_id} className="px-3.5 py-2.5">
            <div className="flex items-baseline gap-2">
              <span className="min-w-0 flex-1 text-[13.5px] font-medium break-words text-foreground">
                {candidate.display}
              </span>
              <span className="flex-none font-mono text-[12.5px] text-foreground-2 tabular-nums">
                {formatBytes(candidate.total_size)}
              </span>
            </div>
            <div className="mt-0.5 text-[12.5px] text-pretty text-foreground-2">
              Kept {dateTime(candidate.captured_at)}
              {candidate.why ? ` · ${candidate.why}` : ""}
            </div>
          </li>
        ))}
      </ul>
      {candidates.length > LIST_SHOWN && (
        <Button
          variant="outline"
          size="sm"
          onClick={() => setAll((value) => !value)}
          className="h-9 text-[13px] max-sm:h-11"
        >
          {all ? `Show the first ${LIST_SHOWN} only` : `Show all ${candidates.length}`}
        </Button>
      )}
    </div>
  );
}
