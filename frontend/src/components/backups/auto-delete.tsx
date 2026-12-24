import { useState } from "react";
import { toast } from "sonner";
import { IconClockPlay, IconDeviceFloppy, IconFlask, IconTrash } from "@tabler/icons-react";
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

/**
 * Auto-delete: the one rule that removes old versions without being asked.
 *
 * It is shown in sentences because a row of numbers does not say what will
 * happen. Every part except "keep the newest" is optional and off at 0, and
 * nothing is removed from this screen without first listing exactly what.
 */

/** The rule as the page shows it: on or off, in words, with the way in to change it. */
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
      description="Old versions are removed by this rule, and only by this rule. Pinned versions are never removed."
      actions={
        <Button variant="outline" size="sm" onClick={onOpen} className="max-sm:h-11">
          <IconTrash className="size-4" />
          Change or run
        </Button>
      }
    >
      <div className="space-y-3 px-4 py-3.5">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={cn(
              "rounded-full border px-2.5 py-0.5 text-[10.5px] font-bold tracking-wide uppercase",
              rule.enabled
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-border bg-muted/40 text-muted-foreground"
            )}
          >
            {rule.enabled ? "On" : "Off"}
          </span>
          <span className="text-[12.5px] text-muted-foreground">
            {rule.enabled
              ? rule.daily
                ? "Runs after each sync and once a day."
                : "Runs after each sync."
              : "Nothing is removed by itself. You can still run it by hand."}
          </span>
        </div>
        {words.length > 0 && (
          <ul className="space-y-1.5 text-[13px]">
            {words.map((line) => (
              <li key={line} className="flex gap-2 text-pretty">
                <span aria-hidden className="mt-[7px] size-1 flex-none rounded-full bg-brand" />
                {line}
              </li>
            ))}
          </ul>
        )}
        {testMode && (
          <p className="flex items-start gap-2 text-[12px] text-amber-300">
            <IconFlask className="mt-px size-3.5 flex-none" />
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
    // "Keep" cannot be nothing: an empty box falls back to the saved number.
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
      <DialogContent className={cn(POP, "sm:max-w-xl")}>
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

  // Without a database store the rule lives in the env file, so a Save could
  // only answer with an error. Preview and a one-off run still work.
  const savable = rule.editable !== false;

  /**
   * Which numbers the list on screen belongs to.
   *
   * Removing versions has no undo, so "Run now" may only ever remove the list
   * that is showing. Change a number and the list is thrown away with it.
   */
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
    apply.mutate(values, {
      onSuccess: (result) => {
        if (result.deleted_count) {
          toast.success(result.message, {
            action:
              result.run_id && onOpenRun
                ? { label: "See the run", onClick: () => onOpenRun(result.run_id!) }
                : undefined,
          });
          onClose();
        } else {
          toast.warning(result.message);
          setPreviewedFor(null);
          preview.reset();
        }
      },
      onError: (error: unknown) => toast.error(errorText(error, "Auto-delete could not run.")),
    });
  }

  const field = (key: NumberKey) => ({
    value: draft[key],
    onChange: (next: string) => edit(key, next),
  });

  return (
    <>
      <DialogHeader className="gap-1.5 px-5 pt-5 pr-12 pb-3">
        <DialogTitle>Auto-delete</DialogTitle>
        <DialogDescription className="text-pretty">
          The rule that removes old versions. Pinned versions are never removed. A box set to 0 is
          switched off.
        </DialogDescription>
      </DialogHeader>

      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto border-t border-border/70 px-5 py-4">
        {!savable && (
          <p className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[12px] text-pretty text-amber-300">
            The rule cannot be saved from here on this instance. You can still look at what it would
            remove, and run it once with the numbers below.
          </p>
        )}

        <section className="space-y-3">
          <ToggleLine
            id="auto-delete-enabled"
            label="Auto-delete is on"
            hint="Runs by itself after a sync finishes."
            checked={enabled}
            onChange={setEnabled}
            disabled={!savable}
          />
          <ToggleLine
            id="auto-delete-daily"
            label="Also run once a day"
            hint="So the age limits below still work in a week with no syncs."
            checked={daily}
            onChange={setDaily}
            disabled={!savable || !enabled}
          />
        </section>

        <section className="space-y-3">
          <div className={EYEBROW}>Always</div>
          <div className="grid gap-3 sm:grid-cols-2">
            <NumberField
              id="rule-keep"
              label="Keep the newest"
              unit="versions of each file"
              {...field("keep")}
            />
            <NumberField
              id="rule-grace"
              label="Never touch a version younger than"
              unit="hours"
              {...field("grace_hours")}
            />
          </div>
        </section>

        <section className="space-y-3">
          <div className={EYEBROW}>A different number per library · 0 = same as above</div>
          <div className="grid grid-cols-3 gap-3">
            <NumberField id="rule-keep-movies" label="Movies" {...field("keep_movies")} />
            <NumberField id="rule-keep-shows" label="Shows" {...field("keep_shows")} />
            <NumberField id="rule-keep-anime" label="Anime" {...field("keep_anime")} />
          </div>
        </section>

        <section className="space-y-3">
          <div className={EYEBROW}>Optional limits · 0 = off</div>
          <div className="grid gap-3 sm:grid-cols-2">
            <NumberField
              id="rule-max-age"
              label="Remove any version older than"
              unit="days"
              {...field("max_age_days")}
            />
            <NumberField
              id="rule-max-gb"
              label="Keep Backups under"
              unit="GB, oldest go first"
              {...field("max_gb")}
            />
            <NumberField
              id="rule-extras"
              label="Remove kept artwork and info files after"
              unit="days"
              {...field("extras_days")}
            />
            <NumberField
              id="rule-unidentified"
              label="Remove unidentified files after"
              unit="days"
              {...field("unidentified_days")}
            />
          </div>
        </section>

        <section className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className={EYEBROW}>What would go right now</div>
            <Button
              variant="outline"
              size="sm"
              onClick={look}
              disabled={preview.isPending}
              className="ml-auto max-sm:h-11"
            >
              {preview.isPending ? "Working it out…" : shown ? "Check again" : "Show the list"}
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
            <p className="text-[12px] text-pretty text-muted-foreground">
              Nothing is removed until you have seen the list. It uses the numbers above, saved or
              not.
            </p>
          )}
          {testMode && (
            <p className="flex items-start gap-2 text-[12px] text-amber-300">
              <IconFlask className="mt-px size-3.5 flex-none" />
              Test mode is on, so “Run now” removes nothing. The list is still the real one.
            </p>
          )}
        </section>
      </div>

      <DialogFooter className={POP_FOOT}>
        {/* On a phone the X at the top closes it; three stacked buttons cover the rule. */}
        <Button variant="ghost" onClick={onClose} className="max-sm:hidden">
          Close
        </Button>
        {savable && (
          <Button
            variant="outline"
            onClick={saveRule}
            disabled={!changed || save.isPending}
            className="max-sm:h-11"
          >
            <IconDeviceFloppy className="size-4" />
            {save.isPending ? "Saving…" : "Save the rule"}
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
                : "Show the list first"
          }
          className="max-sm:h-11"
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
    <div className="flex items-center gap-3">
      <div className="min-w-0 flex-1">
        <Label htmlFor={id} className="text-[13px]">
          {label}
        </Label>
        <p className="text-[12px] text-muted-foreground">{hint}</p>
      </div>
      <Switch
        id={id}
        checked={checked}
        onCheckedChange={(next) => onChange(Boolean(next))}
        disabled={disabled}
      />
    </div>
  );
}

function NumberField({
  id,
  label,
  unit,
  value,
  onChange,
}: {
  id: string;
  label: string;
  /** What the number counts, said after the box. Left out where a heading says it. */
  unit?: string;
  value: string;
  onChange: (next: string) => void;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <Label htmlFor={id} className="text-[12.5px] leading-snug text-pretty">
        {label}
      </Label>
      <div className="mt-auto flex items-center gap-2">
        <Input
          id={id}
          inputMode="numeric"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          className={cn("h-9 font-mono tabular-nums max-sm:h-11", unit ? "w-20" : "w-full")}
        />
        {unit && <span className="min-w-0 text-[11.5px] text-muted-foreground">{unit}</span>}
      </div>
    </div>
  );
}

const LIST_SHOWN = 60;

/** What the rule would remove, grouped by the part of the rule that chose it. */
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
  if (!count) {
    return (
      <p className="rounded-lg border border-border bg-card px-3 py-2.5 text-[12.5px]">
        Nothing. Every version is inside the rule.
      </p>
    );
  }
  const groups = Object.entries(byRule).filter(([, tally]) => tally.count > 0);
  return (
    <div className="space-y-2">
      <p className="text-[13px]">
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
              className="rounded-full border border-border bg-muted/40 px-2.5 py-0.5 text-[11px] text-muted-foreground"
            >
              {RULE_LABELS[ruleId] ?? ruleId} · {tally.count} · {formatBytes(tally.size)}
            </li>
          ))}
        </ul>
      )}
      <ul className="max-h-64 divide-y divide-border/50 overflow-y-auto rounded-xl border border-border bg-card">
        {candidates.slice(0, LIST_SHOWN).map((candidate) => (
          <li key={candidate.capture_id} className="px-3 py-2">
            <div className="flex items-baseline gap-2">
              <span className="min-w-0 flex-1 text-[12.5px] font-medium break-words">
                {candidate.display}
              </span>
              <span className="flex-none font-mono text-[10.5px] text-muted-foreground tabular-nums">
                {formatBytes(candidate.total_size)}
              </span>
            </div>
            <div className="text-[11.5px] text-pretty text-muted-foreground">
              Kept {dateTime(candidate.captured_at)}
              {candidate.why ? ` · ${candidate.why}` : ""}
            </div>
          </li>
        ))}
      </ul>
      {candidates.length > LIST_SHOWN && (
        <p className="text-[11.5px] text-muted-foreground">
          and {candidates.length - LIST_SHOWN} more, not listed here.
        </p>
      )}
    </div>
  );
}
