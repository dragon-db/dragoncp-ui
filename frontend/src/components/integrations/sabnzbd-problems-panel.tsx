import { useRef, useState } from "react";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconCircleCheck,
  IconFolderQuestion,
  IconInfoCircle,
  IconLoader2,
  IconRefresh,
  IconRotateClockwise,
  IconTrash,
} from "@tabler/icons-react";
import { cn } from "@/lib/utils";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { SectionCard, SectionEmpty } from "@/components/layout/section-card";
import { Notice, ToneChip } from "@/components/integrations/library-bits";
import { HeldOnRemote, SabUnavailable } from "@/components/integrations/sabnzbd-bits";
import { sayDone } from "@/components/integrations/sabnzbd-vocab";
import { useDownloads } from "@/hooks/useDownloads";
import {
  useSabClearWarnings,
  useSabOrphanDelete,
  useSabOrphanRetry,
  useSabOrphanRetrying,
  useSabProblems,
  useSabProblemsRefresh,
} from "@/hooks/useSabnzbd";
import { errorText } from "@/lib/api-error";
import type { DownloadItem } from "@/lib/downloads-types";
import type { SabOrphan, SabWarning } from "@/lib/sabnzbd-types";
import { dateTime, stamp } from "@/lib/time";

const WARNING_TONE = { error: "crit", warning: "warn", info: "muted" } as const;
const WARNING_ICON = {
  error: IconAlertTriangle,
  warning: IconAlertTriangle,
  info: IconInfoCircle,
} as const;

/**
 * What SABnzbd says is wrong: job folders it left behind and no longer has in
 * its queue, and its own warnings. An orphaned job can be put back in the
 * queue, or deleted by SABnzbd after the password is entered again.
 */
export function SabnzbdProblemsPanel({ onOpenSettings }: { onOpenSettings: () => void }) {
  const problems = useSabProblems();
  const refresh = useSabProblemsRefresh();
  const downloads = useDownloads();
  const clear = useSabClearWarnings();
  const retrying = useSabOrphanRetrying() > 0;
  const [deleting, setDeleting] = useState<string[] | null>(null);
  const data = problems.data;

  if (problems.isLoading) {
    return (
      <div className="space-y-2">
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }
  if (problems.isError || !data || data.state !== "ok") {
    return (
      <SabUnavailable
        state={data?.state}
        message={data?.message ?? errorText(problems.error, "")}
        onOpenSettings={onOpenSettings}
      />
    );
  }

  const orphans = data.orphans ?? [];
  const warnings = data.warnings ?? [];
  const held = new Map<string, DownloadItem>(
    (downloads.data?.items ?? []).map((item) => [item.key, item])
  );
  const more = (data.warnings_total ?? warnings.length) - warnings.length;

  const runClear = async () => {
    try {
      sayDone(await clear.mutateAsync());
    } catch (failure) {
      toast.error(errorText(failure, "SABnzbd did not clear them."));
    }
  };

  const runRefresh = () =>
    refresh.mutate(undefined, {
      onError: (failure) => toast.error(errorText(failure, "SABnzbd did not answer.")),
    });

  return (
    <div className="space-y-4">
      {data.rehearsal && (
        <Notice tone="muted" icon={IconInfoCircle}>
          Test mode is active — actions run every safety check without changing SABnzbd.
        </Notice>
      )}

      <SectionCard
        label={orphans.length > 0 ? `Orphaned jobs · ${orphans.length}` : "Orphaned jobs"}
        description="Folders left in SABnzbd's unfinished folder that are no longer in its queue."
        actions={
          <>
            {orphans.length > 1 && (
              <Button
                size="sm"
                variant="outline"
                className="h-8 border-border/70 bg-well/70 hover:bg-elevated dark:bg-well/70"
                onClick={() => setDeleting(orphans.map((orphan) => orphan.name))}
                disabled={retrying}
              >
                <IconTrash className="size-3.5" />
                Delete all
              </Button>
            )}
            <Button
              size="sm"
              variant="outline"
              className="h-8 border-border/70 bg-well/70 hover:bg-elevated dark:bg-well/70"
              onClick={runRefresh}
              disabled={refresh.isPending}
            >
              <IconRefresh className={cn("size-3.5", refresh.isPending && "animate-spin")} />
              Refresh
            </Button>
          </>
        }
      >
        {data.orphans_error ? (
          <p className="px-3.5 py-4 text-[13px] text-amber-300">
            SABnzbd could not list them: {data.orphans_error}
          </p>
        ) : orphans.length === 0 ? (
          <SectionEmpty icon={IconCircleCheck} title="No orphaned jobs" />
        ) : (
          <ul className="divide-y divide-border/70">
            {orphans.map((orphan) => (
              <OrphanRow
                key={orphan.name}
                orphan={orphan}
                held={orphan.key ? held.get(orphan.key) : undefined}
                onDelete={() => setDeleting([orphan.name])}
              />
            ))}
          </ul>
        )}
      </SectionCard>

      <SectionCard
        label={
          warnings.length > 0 ? `Warnings · ${data.warnings_total ?? warnings.length}` : "Warnings"
        }
        description="Reported by SABnzbd, newest first."
        actions={
          warnings.length > 0 ? (
            <Button
              size="sm"
              variant="outline"
              className="h-8 border-border/70 bg-well/70 hover:bg-elevated dark:bg-well/70"
              onClick={runClear}
              disabled={clear.isPending}
            >
              {clear.isPending && <IconLoader2 className="size-3.5 animate-spin" />}
              Clear all
            </Button>
          ) : undefined
        }
      >
        {data.warnings_error ? (
          <p className="px-3.5 py-4 text-[13px] text-amber-300">
            SABnzbd could not list them: {data.warnings_error}
          </p>
        ) : warnings.length === 0 ? (
          <SectionEmpty icon={IconCircleCheck} title="SABnzbd reports no warnings" />
        ) : (
          <ul className="divide-y divide-border/70">
            {warnings.map((warning, index) => (
              <WarningRow key={`${warning.at}-${index}`} warning={warning} />
            ))}
            {more > 0 && (
              <li className="px-3.5 py-2.5 text-[12.5px] text-muted-foreground">
                and {more} older ones in SABnzbd
              </li>
            )}
          </ul>
        )}
      </SectionCard>

      <DeleteOrphans
        names={deleting}
        rehearsal={Boolean(data.rehearsal)}
        onClose={() => setDeleting(null)}
      />
    </div>
  );
}

function OrphanRow({
  orphan,
  held,
  onDelete,
}: {
  orphan: SabOrphan;
  held: DownloadItem | undefined;
  onDelete: () => void;
}) {
  const retry = useSabOrphanRetry();
  const runRetry = async () => {
    try {
      sayDone(await retry.mutateAsync(orphan.name));
    } catch (failure) {
      toast.error(errorText(failure, "SABnzbd did not put it back."));
    }
  };

  return (
    <li className="flex flex-col gap-3 px-4 py-4 transition-colors hover:bg-white/[0.025] sm:flex-row sm:items-center sm:px-5">
      <div className="min-w-0 flex-1 space-y-1.5">
        <div className="flex items-start gap-2">
          <IconFolderQuestion className="mt-0.5 size-4 shrink-0 text-amber-400" />
          <span className="min-w-0 flex-1 text-[14px] leading-snug font-medium [overflow-wrap:anywhere] text-foreground">
            {orphan.name}
          </span>
        </div>
        <HeldOnRemote item={held} />
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" onClick={runRetry} disabled={retry.isPending}>
          {retry.isPending ? (
            <IconLoader2 className="size-3.5 animate-spin" />
          ) : (
            <IconRotateClockwise className="size-3.5" />
          )}
          Re-queue
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className="text-rose-300 hover:bg-rose-500/10 hover:text-rose-200"
          onClick={onDelete}
          disabled={retry.isPending}
        >
          <IconTrash className="size-3.5" />
          Delete
        </Button>
      </div>
    </li>
  );
}

function WarningRow({ warning }: { warning: SabWarning }) {
  return (
    <li className="space-y-1.5 px-4 py-3.5 transition-colors hover:bg-white/[0.025] sm:px-5">
      <div className="flex items-center gap-2.5">
        <ToneChip
          tone={WARNING_TONE[warning.kind]}
          icon={WARNING_ICON[warning.kind]}
          label={warning.kind}
          size="sm"
        />
        {warning.at && (
          <span
            className="font-mono text-[11.5px] text-muted-foreground tabular-nums"
            title={dateTime(warning.at)}
          >
            {stamp(warning.at)}
          </span>
        )}
      </div>
      <p className="text-[13px] leading-relaxed [overflow-wrap:anywhere] text-foreground-2">
        {warning.text}
      </p>
    </li>
  );
}

/** The password, asked again, before SABnzbd deletes orphaned jobs. */
function DeleteOrphans({
  names,
  rehearsal,
  onClose,
}: {
  names: string[] | null;
  rehearsal: boolean;
  onClose: () => void;
}) {
  const remove = useSabOrphanDelete();
  const [password, setPassword] = useState("");
  const [refused, setRefused] = useState("");
  const field = useRef<HTMLInputElement>(null);
  const count = names?.length ?? 0;

  const close = () => {
    setPassword("");
    setRefused("");
    onClose();
  };

  const run = async () => {
    if (!names || !password || remove.isPending) return;
    setRefused("");
    try {
      sayDone(await remove.mutateAsync({ names, password }));
      close();
    } catch (failure) {
      const code = (failure as { response?: { data?: { code?: string } } })?.response?.data?.code;
      const text = errorText(failure, "SABnzbd did not delete it.");
      if (code === "INVALID_CREDENTIALS" || code === "TOO_MANY_ATTEMPTS") {
        setRefused(text);
        setPassword("");
        field.current?.focus();
      } else {
        toast.error(text);
        close();
      }
    }
  };

  return (
    <AlertDialog
      open={names !== null}
      // Escape does not close it while SABnzbd is still deleting.
      onOpenChange={(open) => !open && !remove.isPending && close()}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>
            {count === 1 ? "Delete this orphaned job?" : `Delete ${count} orphaned jobs?`}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {count === 1 ? (
              <span className="[overflow-wrap:anywhere]">{names?.[0]}</span>
            ) : (
              `All ${count} listed folders`
            )}{" "}
            {rehearsal
              ? "would be deleted from SABnzbd's unfinished folder. Test mode is active, so nothing is deleted."
              : "will be permanently deleted from SABnzbd's unfinished folder on disk. This cannot be undone."}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <form
          className="space-y-1.5"
          onSubmit={(event) => {
            event.preventDefault();
            run();
          }}
        >
          <label htmlFor="sab-orphan-password" className="text-[12.5px] font-medium">
            Your password
          </label>
          <Input
            ref={field}
            id="sab-orphan-password"
            type="password"
            autoComplete="current-password"
            autoFocus
            value={password}
            aria-invalid={Boolean(refused)}
            onChange={(event) => setPassword(event.target.value)}
          />
          {refused && <p className="text-[12.5px] text-rose-300">{refused}</p>}
        </form>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={remove.isPending}>Cancel</AlertDialogCancel>
          <Button variant="destructive" disabled={!password || remove.isPending} onClick={run}>
            {remove.isPending && <IconLoader2 className="size-3.5 animate-spin" />}
            {rehearsal ? "Rehearse" : "Delete"}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
