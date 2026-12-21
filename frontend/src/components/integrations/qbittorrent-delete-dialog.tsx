import { useRef, useState } from "react";
import { toast } from "sonner";
import { IconInfoCircle, IconLoader2 } from "@tabler/icons-react";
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
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { CrossMark, PrivacyBadge } from "@/components/integrations/qbittorrent-bits";
import { FILES_STAY_WORDS, linkedOnly } from "@/components/integrations/qbittorrent-vocab";
import { sayDone } from "@/components/integrations/sabnzbd-vocab";
import { useQbitDelete } from "@/hooks/useQbittorrent";
import { errorText } from "@/lib/api-error";
import type { QbitTorrent } from "@/lib/qbittorrent-types";
import { formatBytes } from "@/lib/units";

/**
 * Delete one public torrent from qBittorrent. Requires password re-confirmation,
 * and files are only deleted when explicitly checked and not shared/in library.
 */
export function QbitDeleteDialog({
  torrent,
  rehearsal,
  onClose,
  onDone,
}: {
  torrent: QbitTorrent | null;
  rehearsal: boolean;
  onClose: () => void;
  onDone: () => void;
}) {
  // Held here, above the pop-up's body, so Escape can be refused while
  // qBittorrent is still removing it.
  const remove = useQbitDelete();

  return (
    <AlertDialog
      open={torrent !== null}
      onOpenChange={(open) => !open && !remove.isPending && onClose()}
    >
      <AlertDialogContent>
        {torrent && (
          <DeleteBody
            key={torrent.hash}
            torrent={torrent}
            remove={remove}
            rehearsal={rehearsal}
            onClose={onClose}
            onDone={onDone}
          />
        )}
      </AlertDialogContent>
    </AlertDialog>
  );
}

function DeleteBody({
  torrent,
  remove,
  rehearsal,
  onClose,
  onDone,
}: {
  torrent: QbitTorrent;
  remove: ReturnType<typeof useQbitDelete>;
  rehearsal: boolean;
  onClose: () => void;
  onDone: () => void;
}) {
  const [withFiles, setWithFiles] = useState(false);
  const [password, setPassword] = useState("");
  const [refused, setRefused] = useState("");
  const field = useRef<HTMLInputElement>(null);
  const filesStay = torrent.files_stay;
  const files = withFiles && !filesStay;
  // Its file names are its own, and the data behind them is another torrent's too.
  const linked = !filesStay && linkedOnly(torrent);
  const holders =
    torrent.links_count === 1
      ? "Another torrent holds hard links to the same data, so that torrent keeps working."
      : `${torrent.links_count} other torrents hold hard links to the same data, so they keep working.`;

  const run = async () => {
    if (!password || remove.isPending) return;
    setRefused("");
    try {
      sayDone(await remove.mutateAsync({ hash: torrent.hash, with_files: files, password }));
      onDone();
    } catch (failure) {
      const code = (failure as { response?: { data?: { code?: string } } })?.response?.data?.code;
      const text = errorText(failure, "qBittorrent did not remove it.");
      if (code === "INVALID_CREDENTIALS" || code === "TOO_MANY_ATTEMPTS") {
        setRefused(text);
        setPassword("");
        field.current?.focus();
      } else {
        toast.error(text);
        onClose();
      }
    }
  };

  return (
    <>
      <AlertDialogHeader>
        <AlertDialogTitle>Delete torrent from qBittorrent?</AlertDialogTitle>
        <AlertDialogDescription render={<div />} className="space-y-2.5">
          <div className="space-y-1.5 rounded-lg border border-border/70 bg-well/60 px-3 py-2">
            <p className="font-medium [overflow-wrap:anywhere] text-foreground">{torrent.name}</p>
            <div className="flex flex-wrap items-center gap-1.5">
              <PrivacyBadge item={torrent} size="sm" />
              <CrossMark torrent={torrent} />
              <span className="font-mono text-[11.5px] text-muted-foreground tabular-nums">
                {formatBytes(torrent.size_bytes)}
              </span>
            </div>
          </div>
          <p className="text-[13px]">
            {rehearsal
              ? "Test mode is active — every safety check runs, and nothing is removed."
              : files
                ? linked
                  ? `Removes the torrent from qBittorrent and deletes its own copies of the files. ${holders} This cannot be undone.`
                  : "Removes the torrent from qBittorrent and permanently deletes its files from disk. This cannot be undone."
                : "Removes the torrent from qBittorrent only. Downloaded files stay on disk."}
          </p>
        </AlertDialogDescription>
      </AlertDialogHeader>

      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          run();
        }}
      >
        {filesStay ? (
          <p className="flex items-start gap-2 rounded-lg border border-border bg-muted/30 px-3 py-2 text-[12.5px] text-foreground-2">
            <IconInfoCircle className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
            {FILES_STAY_WORDS[filesStay]}
          </p>
        ) : (
          <label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-border px-3 py-2.5 text-[13px] transition-colors hover:bg-muted/20">
            <Checkbox
              checked={withFiles}
              onCheckedChange={(checked) => setWithFiles(checked === true)}
              className="mt-0.5"
            />
            <span>
              <span className="font-medium text-foreground">
                {linked
                  ? "Also delete this torrent's copies of the files"
                  : "Also delete files from disk"}
              </span>
              <span className="block text-[12px] text-muted-foreground">
                {linked
                  ? `${holders} Little or no disk space is freed until ${
                      torrent.links_count === 1 ? "that one goes" : "they go"
                    } too.`
                  : `${formatBytes(torrent.size_bytes)} on disk.`}
                {torrent.used_by_library ? " Hard-linked library files stay intact." : ""}
              </span>
            </span>
          </label>
        )}

        <div className="space-y-1.5">
          <label htmlFor="qbit-delete-password" className="text-[12.5px] font-medium">
            Confirm your password
          </label>
          <Input
            ref={field}
            id="qbit-delete-password"
            type="password"
            autoComplete="current-password"
            autoFocus
            value={password}
            aria-invalid={Boolean(refused)}
            onChange={(event) => setPassword(event.target.value)}
          />
          {refused && <p className="text-[12.5px] text-rose-300">{refused}</p>}
        </div>
      </form>

      <AlertDialogFooter>
        <AlertDialogCancel disabled={remove.isPending}>Cancel</AlertDialogCancel>
        <Button variant="destructive" disabled={!password || remove.isPending} onClick={run}>
          {remove.isPending && <IconLoader2 className="size-3.5 animate-spin" />}
          {rehearsal ? "Rehearse" : files ? "Delete with files" : "Delete torrent"}
        </Button>
      </AlertDialogFooter>
    </>
  );
}
