import { useEffect, useRef, useState, type FormEvent } from "react";
import { Dialog } from "@base-ui/react/dialog";
import { IconAlertTriangle, IconFlask, IconPlus, IconRefresh } from "@tabler/icons-react";
import { formatSize } from "@/components/dashboard/disk-utils";
import { useDownloads, useDownloadsRemove, useDownloadsReview } from "@/hooks/useDownloads";
import { errorText } from "@/lib/api-error";
import type { DownloadReviewItem, DownloadsReview as ReviewData } from "@/lib/downloads-types";
import type { SpaceJob } from "@/lib/remote-space-types";
import type { StorageDisk } from "@/lib/storage-types";
import { cn } from "@/lib/utils";
import { PrivacyMark } from "./download-details";
import { percentAfter, torrentFacts } from "./vocab";

/**
 * The review of leftover downloads: each one read again on the remote server,
 * what happens to it, and the password that starts the run. The run itself is
 * shown by the same pop-up the Library tab uses.
 *
 * A torrent whose files another torrent also seeds frees nothing by itself.
 * The review names those other torrents (2.4.4), says which are kept, and
 * offers to add the ones that can go, all at once or one by one, so the whole
 * group is decided together. It never adds more than one run takes.
 */

function line(item: DownloadReviewItem): { text: string; stopped: boolean } {
  if (item.gone) return { text: "Already gone from the remote server.", stopped: true };
  if (item.stop) return { text: item.stop, stopped: true };
  return { text: item.does, stopped: false };
}

export function DownloadsReview({
  keys,
  disk,
  onClose,
  onStarted,
  onAdd,
}: {
  keys: string[];
  disk: StorageDisk | undefined;
  onClose: () => void;
  onStarted: (job: SpaceJob) => void;
  /** Review these too: the other torrents on the same files. */
  onAdd: (keys: string[]) => void;
}) {
  const review = useDownloadsReview();
  const start = useDownloadsRemove();
  // The list this was opened from knows the most one run takes. It is not asked again.
  const max = useDownloads(false).data?.max_items ?? 100;
  const [password, setPassword] = useState("");
  const [refused, setRefused] = useState<{ text: string; password: boolean } | null>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const asked = useRef(false);

  const { mutate: ask } = review;
  useEffect(() => {
    if (asked.current) return;
    asked.current = true;
    ask(keys);
  }, [ask, keys]);

  const data: ReviewData | undefined = review.data;
  useEffect(() => {
    if (data) passwordRef.current?.focus({ preventScroll: true });
  }, [data]);

  if (review.isError) {
    return (
      <>
        <div className="pop-body">
          <div>
            <Dialog.Title render={<h2 />}>Could not check these</Dialog.Title>
            <p className="sub">
              {errorText(review.error, "The server did not answer. Nothing was removed.")}
            </p>
          </div>
        </div>
        <div className="pop-foot">
          <div className="foot-row">
            <p className="fine">Nothing was removed.</p>
            <button type="button" className="btn" onClick={() => review.mutate(keys)}>
              Try again
            </button>
          </div>
        </div>
      </>
    );
  }

  if (!data) {
    return (
      <div className="pop-body">
        <div>
          <Dialog.Title render={<h2 />}>Checking what you picked</Dialog.Title>
          <p className="sub">
            Asking the download clients again and reading each download's files on the remote
            server.
          </p>
        </div>
        <p className="loading" role="status">
          <IconRefresh className="ico spin" aria-hidden />
          Checking {keys.length} {keys.length === 1 ? "download" : "downloads"}…
        </p>
      </div>
    );
  }

  const can = data.items.filter((item) => !item.stop && !item.gone);
  const left = data.items.length - can.length;
  const after = percentAfter(disk, data.totals.frees_bytes);
  const ready = can.length > 0 && password.length > 0 && !start.isPending && !review.isPending;
  // Torrents on the same files as one being removed, that could go and are not here.
  const addable = [
    ...new Set(
      can.flatMap((item) =>
        (item.shared ?? [])
          .filter((row) => row.can_pick && !row.in_review && !keys.includes(row.key))
          .map((row) => row.key)
      )
    ),
  ];
  // The server refuses a review over its limit, so only as many as still fit are added.
  const room = Math.max(0, max - keys.length);
  const fits = addable.slice(0, room);
  const leftOut = addable.length - fits.length;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    setRefused(null);
    start.mutate(
      {
        items: can.map((item) => item.key),
        seen: Object.fromEntries(can.map((item) => [item.key, item.seen])),
        password,
      },
      {
        onSuccess: onStarted,
        onError: (error) => {
          const code = (error as { response?: { data?: { code?: string } } })?.response?.data?.code;
          const wrong = code === "INVALID_CREDENTIALS" || code === "TOO_MANY_ATTEMPTS";
          // Something changed after this review was read: show it as it is now.
          if (code === "REVIEW_CHANGED") review.mutate(keys);
          setRefused({
            text: errorText(error, "The server did not answer. Nothing was removed."),
            password: wrong,
          });
          if (wrong) {
            setPassword("");
            passwordRef.current?.focus();
          }
        },
      }
    );
  };

  return (
    <>
      <div className="pop-body">
        <div>
          <Dialog.Title render={<h2 />}>
            {can.length
              ? `Remove ${can.length} ${can.length === 1 ? "download" : "downloads"} from the remote server`
              : "Nothing here can be removed right now"}
          </Dialog.Title>
          <p className="sub">
            No library file uses these. Removing a download cannot be undone, and a torrent stops
            seeding.
          </p>
        </div>

        {data.rehearsal && (
          <p className="testnote">
            <IconFlask className="ico" aria-hidden />
            Test mode: this run is a rehearsal. It makes every check and records what it would do.
            Nothing is removed.
          </p>
        )}

        <div className="figs">
          <div className="fig ok">
            <span>Frees</span>
            <b>{formatSize(data.totals.frees_bytes)}</b>
          </div>
          <div className="fig">
            <span>Shared, stays</span>
            <b>{formatSize(data.totals.stays_bytes)}</b>
            <small>files something else also has a name for</small>
          </div>
          <div className="fig">
            <span>Remote disk after</span>
            <b>{after == null ? "—" : `${after.toFixed(1)}%`}</b>
            <small>
              {disk?.percent == null ? "no reading yet" : `now ${disk.percent.toFixed(1)}%`}
            </small>
          </div>
        </div>

        {addable.length > 0 && (
          <div className="addmore">
            <IconAlertTriangle className="ico" aria-hidden />
            <span>
              <b>
                {addable.length === 1
                  ? "One other torrent seeds the same files"
                  : `${addable.length} other torrents seed the same files`}
              </b>
              <span>
                The files only leave the remote server when every torrent on them is removed.
                {leftOut === 0
                  ? addable.length > 1
                    ? " Add them all here, or one by one below."
                    : ""
                  : fits.length > 0
                    ? ` A run takes at most ${max} at a time, so only ${fits.length} of them ${
                        fits.length === 1 ? "fits" : "fit"
                      } in this one. The rest can go in the next run.`
                    : ` A run takes at most ${max} at a time and this one is full. Remove these first, then review the others.`}
              </span>
            </span>
            {fits.length > 0 && (
              <button type="button" className="btn" onClick={() => onAdd(fits)}>
                <IconPlus className="ico" aria-hidden />
                {leftOut > 0
                  ? `Review ${fits.length} more too`
                  : fits.length === 1
                    ? "Review it too"
                    : `Review all ${fits.length} too`}
              </button>
            )}
          </div>
        )}

        <div>
          <h3>What happens to each</h3>
          <ul className="what">
            {data.items.map((item) => {
              const said = line(item);
              return (
                <li key={item.key} className={cn(said.stopped && "stopped halted")}>
                  <b>{item.label}</b>
                  <span className="does">
                    {item.what ? `${item.what}. ` : ""}
                    {said.text}
                  </span>
                  {!said.stopped &&
                    item.warnings.map((warning) => (
                      <span className="does" key={warning.kind}>
                        {warning.text}
                      </span>
                    ))}
                  {said.stopped ? (
                    <span className="run halt">
                      <IconAlertTriangle className="ico" aria-hidden />
                      Left alone
                    </span>
                  ) : (
                    <span className="sz">{formatSize(item.frees_bytes)}</span>
                  )}
                  {(item.shared ?? []).length > 0 && (
                    <ul className="held">
                      {(item.shared ?? []).map((row) => (
                        <li key={row.key} className={cn(!row.in_review && "keep")}>
                          <span className="row">
                            <span className="t">
                              <span className="n">{row.name}</span>
                              <span className="w">{torrentFacts(row) || row.client_name}</span>
                              <span className="w">
                                {row.in_review
                                  ? "Same files. In this review too."
                                  : row.can_pick
                                    ? "Same files. Not picked, so the files stay for it."
                                    : `Same files. Kept, so the files stay: ${row.why}`}
                              </span>
                              {room > 0 && addable.length > 1 && addable.includes(row.key) && (
                                <button
                                  type="button"
                                  className="btn"
                                  onClick={() => onAdd([row.key])}
                                >
                                  <IconPlus className="ico" aria-hidden />
                                  Review it too<span className="sr">: {row.name}</span>
                                </button>
                              )}
                            </span>
                            <PrivacyMark item={row} />
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </li>
              );
            })}
          </ul>
        </div>

        <p className="fine">
          Right before each one is removed, DragonCP asks its download client and reads the remote
          server again. Anything that changed is skipped and the rest carry on. A private-tracker
          torrent is never removed.
          {left > 0 && can.length > 0
            ? ` ${left} of what you picked ${left === 1 ? "is" : "are"} left alone, as shown above.`
            : ""}
        </p>
      </div>

      <div className="pop-foot">
        {refused && (
          <p className="err" role="alert">
            {refused.text}
          </p>
        )}
        {can.length ? (
          <form className="pw" onSubmit={submit}>
            <div>
              <label htmlFor="rs-dl-password">Your password</label>
              <input
                ref={passwordRef}
                id="rs-dl-password"
                className={cn("field", refused?.password && "bad")}
                type="password"
                autoComplete="current-password"
                placeholder="Enter it again to confirm"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </div>
            <button type="button" className="btn quiet" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="btn danger" disabled={!ready}>
              {start.isPending
                ? "Starting…"
                : data.rehearsal
                  ? "Run the rehearsal"
                  : "Remove from remote server"}
            </button>
          </form>
        ) : (
          <div className="foot-row">
            <p className="fine">Nothing was removed.</p>
            <button type="button" className="btn" onClick={onClose}>
              Close
            </button>
          </div>
        )}
      </div>
    </>
  );
}
