import { useState } from "react";
import { toast } from "sonner";
import {
  IconDatabaseCog,
  IconDeviceFloppy,
  IconFolderQuestion,
  IconTrash,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { PageHeaderMenu } from "@/components/layout/page-header";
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
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/explore-format";
import { useRetentionApply, useRetentionPreview, useSaveRetention } from "@/hooks/useBackups";
import type { DiskUsage, RetentionRule } from "@/lib/backup-types";
import { RealDataWarning } from "@/components/backups/real-data-warning";

/**
 * Disk pressure and the retention rule.
 *
 * Disk usage is shown and never acted on: pruning keyed to free space fires at
 * unpredictable moments, which for a recovery tool is exactly the wrong
 * property. The number goes in front of the operator and the decision stays
 * theirs.
 */

export function DiskBar({ disk }: { disk: DiskUsage | null }) {
  if (!disk) return null;
  const tone =
    disk.percent_used >= 90 ? "bg-rose-500" : disk.percent_used >= 75 ? "bg-amber-500" : "bg-brand";

  return (
    <div className="rounded-xl border border-border bg-card px-4 py-3">
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <span className="font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
          Backup disk
        </span>
        <span className="font-mono text-[11px] tabular-nums">
          {formatBytes(disk.free)} free of {formatBytes(disk.total)}
        </span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
        <div
          className={cn("h-full rounded-full", tone)}
          style={{ width: `${disk.percent_used}%` }}
        />
      </div>
      <div className="mt-1.5 text-[11px] text-muted-foreground">
        {disk.percent_used}% used
        {disk.percent_used >= 75 && " — old versions are worth pruning"}
      </div>
    </div>
  );
}

export function RetentionDialog({
  open,
  onOpenChange,
  rule,
  testMode,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  rule: RetentionRule;
  /** Test mode is on: removing versions is still real, and the dialog must say so. */
  testMode: boolean;
}) {
  const [keep, setKeep] = useState(String(rule.keep));
  const [grace, setGrace] = useState(String(rule.grace_hours));
  // Ticked against one previewed set, in one sitting. Editing the rule or
  // closing the dialog clears it, the same way either clears the preview.
  const [acknowledged, setAcknowledged] = useState(false);
  const preview = useRetentionPreview();
  const apply = useRetentionApply();
  const save = useSaveRetention();

  const values = { keep: Number(keep) || rule.keep, grace_hours: Number(grace) || 0 };
  const changed = values.keep !== rule.keep || values.grace_hours !== rule.grace_hours;

  // The backend reports whether it has a writable store. Without one the rule
  // lives in the env file and a restart, so offering a Save that can only
  // return an error is worse than saying so. Preview and a one-off clean-up
  // still work — they do not persist anything.
  const savable = rule.editable !== false;

  /**
   * Which rule the shown preview belongs to.
   *
   * Removing versions has no undo, so the button may only ever delete the set
   * that is on screen. Editing the numbers after previewing used to leave the
   * old list visible while the button applied the NEW rule — preview "keep 10",
   * type 1, and it would delete the far larger keep-1 set unseen.
   */
  const [previewedFor, setPreviewedFor] = useState<string | null>(null);
  const signature = `${values.keep}:${values.grace_hours}`;
  const previewIsCurrent = Boolean(preview.data) && previewedFor === signature;

  function editRule(setter: (next: string) => void, next: string) {
    setter(next);
    setPreviewedFor(null);
    setAcknowledged(false);
    preview.reset();
  }

  function changeOpen(next: boolean) {
    if (!next) setAcknowledged(false);
    onOpenChange(next);
  }

  const removable = previewIsCurrent && Boolean(preview.data?.candidate_count);

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Retention</DialogTitle>
          <DialogDescription className="text-[12.5px]">
            How many old versions of each movie or episode to keep. Pinned versions are never
            removed, and neither is anything newer than the grace period. Saved settings live in the
            database, so they take effect without a restart.
          </DialogDescription>
        </DialogHeader>

        {!savable && (
          <div className="rounded-lg border border-amber-500/35 bg-amber-500/[0.08] px-3 py-2.5 text-[12.5px] text-amber-400">
            No settings store is available, so this rule can only be changed in
            <code className="mx-1 font-mono text-[11.5px]">dragoncp_env.env</code>
            on the server. You can still preview and run a one-off clean-up below.
          </div>
        )}

        <div className="grid grid-cols-2 gap-4">
          <div className="space-y-1.5">
            <Label htmlFor="retention-keep">Versions to keep</Label>
            <Input
              id="retention-keep"
              type="number"
              min={1}
              max={50}
              value={keep}
              disabled={!savable}
              onChange={(event) => editRule(setKeep, event.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="retention-grace">Grace period (hours)</Label>
            <Input
              id="retention-grace"
              type="number"
              min={0}
              value={grace}
              disabled={!savable}
              onChange={(event) => editRule(setGrace, event.target.value)}
            />
          </div>
        </div>

        {preview.data && previewIsCurrent && (
          <div className="rounded-lg border border-border bg-muted/25 px-3 py-2.5 text-[12.5px]">
            {preview.data.candidate_count === 0 ? (
              <span className="text-muted-foreground">
                Nothing would be removed under this rule.
              </span>
            ) : (
              <>
                <div className="mb-1.5">
                  <strong>{preview.data.candidate_count}</strong> version(s) would be removed,
                  reclaiming <strong>{formatBytes(preview.data.candidate_size)}</strong>.
                </div>
                <ul className="max-h-40 space-y-0.5 overflow-y-auto">
                  {preview.data.candidates.slice(0, 20).map((candidate) => (
                    <li key={candidate.capture_id} className="truncate text-muted-foreground">
                      {candidate.display}
                    </li>
                  ))}
                </ul>
                {preview.data.candidate_count > 20 && (
                  <div className="mt-1 text-[11px] text-muted-foreground">
                    …and {preview.data.candidate_count - 20} more
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {!previewIsCurrent && (
          <p className="text-[12px] text-muted-foreground">
            Preview to see exactly which versions this rule would remove. Nothing can be removed
            until you have, and editing the numbers means previewing again.
          </p>
        )}

        {testMode && removable && (
          <RealDataWarning
            consequence="delete real backups"
            acknowledgement="I understand these versions are deleted for real"
            acknowledged={acknowledged}
            onAcknowledge={setAcknowledged}
          />
        )}

        <DialogFooter className="gap-2 sm:justify-between">
          <Button
            variant="secondary"
            disabled={save.isPending || !changed || !savable}
            onClick={() =>
              save.mutate(values, {
                onSuccess: () => toast.success("Retention saved"),
                onError: () => toast.error("Could not save retention"),
              })
            }
          >
            <IconDeviceFloppy className="size-4" />
            {save.isPending ? "Saving…" : "Save rule"}
          </Button>
          <div className="flex gap-2">
            <Button
              variant="outline"
              onClick={() =>
                preview.mutate(values, { onSuccess: () => setPreviewedFor(signature) })
              }
              disabled={preview.isPending}
            >
              {preview.isPending ? "Checking…" : "Preview"}
            </Button>
            <Button
              variant="destructive"
              disabled={apply.isPending || !removable || (testMode && !acknowledged)}
              onClick={() =>
                apply.mutate(values, {
                  onSuccess: (result) => {
                    toast.success(result.message);
                    preview.reset();
                    setPreviewedFor(null);
                    changeOpen(false);
                  },
                  onError: () => toast.error("Could not apply retention"),
                })
              }
            >
              <IconTrash className="size-4" />
              {apply.isPending ? "Removing…" : "Remove them now"}
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * The Backups page's two standing actions, on the title's row: as buttons
 * from `sm` up, in a "⋯" menu on a phone, so the title and its controls share
 * one line there (operator, 2026-10-20).
 */
export function HousekeepingActions({
  onOpenRetention,
  onRebuild,
  rebuilding,
}: {
  onOpenRetention: () => void;
  onRebuild: () => void;
  rebuilding: boolean;
}) {
  return (
    <div className="flex shrink-0 items-center gap-2">
      <Button
        variant="outline"
        size="sm"
        onClick={onOpenRetention}
        className="hidden sm:inline-flex"
      >
        <IconTrash className="size-4" />
        Retention
      </Button>
      <Button
        variant="outline"
        size="sm"
        onClick={onRebuild}
        disabled={rebuilding}
        className="hidden sm:inline-flex"
      >
        <IconDatabaseCog className="size-4" />
        {rebuilding ? "Rebuilding…" : "Rebuild index"}
      </Button>
      <PageHeaderMenu
        items={[
          { label: "Retention", icon: IconTrash, onSelect: onOpenRetention },
          {
            label: rebuilding ? "Rebuilding…" : "Rebuild index",
            icon: IconDatabaseCog,
            onSelect: onRebuild,
            disabled: rebuilding,
          },
        ]}
      />
    </div>
  );
}

/** Under the page's description: backups nobody could identify. Nothing when there are none. */
export function HousekeepingNotices({ unsortedCount }: { unsortedCount: number }) {
  if (unsortedCount <= 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/35 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-400">
        <IconFolderQuestion className="size-3.5" />
        {unsortedCount} unidentified
      </span>
    </div>
  );
}
