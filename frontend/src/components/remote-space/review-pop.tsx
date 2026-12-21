import { useEffect, useRef, useState, type FormEvent } from "react";
import { Dialog } from "@base-ui/react/dialog";
import {
  IconAlertTriangle,
  IconArrowUp,
  IconCheck,
  IconFlask,
  IconLock,
  IconRefresh,
  IconX,
} from "@tabler/icons-react";
import { toast } from "sonner";
import { formatSize } from "@/components/dashboard/disk-utils";
import {
  useSpaceDelete,
  useSpaceJob,
  useSpaceRename,
  useSpaceReview,
} from "@/hooks/useRemoteSpace";
import { errorText } from "@/lib/api-error";
import { applyLabel } from "@/lib/rename-types";
import {
  RUN_STEPS,
  type JobItem,
  type ReviewItem,
  type SpaceJob,
  type SpaceReview,
} from "@/lib/remote-space-types";
import type { StorageDisk } from "@/lib/storage-types";
import { cn } from "@/lib/utils";
import { DOWNLOAD_RUN_STEPS, type HolderRow } from "@/lib/downloads-types";
import { DownloadsReview } from "./downloads-review";
import { PrivacyMark } from "./download-details";
import { STATE_LABEL, percentAfter, seedingWords, torrentRecord, uploadingNow } from "./vocab";

/**
 * The page's one pop-up: the review of what was ticked, then the run, then
 * what it did. Centred on a computer, rising from the bottom on a phone.
 *
 * Opening it asks the server to check every ticked season and film again,
 * file by file; the figures here are that answer, never the list's.
 */

export type SpacePop =
  | { kind: "review"; keys: string[] }
  /** The review of leftover downloads ticked on the other tab. */
  | { kind: "downloads"; keys: string[] }
  | { kind: "job"; jobId: string };

interface Props {
  pop: SpacePop | null;
  /** The remote disk's last reading, for "Remote disk after". */
  disk: StorageDisk | undefined;
  onClose: () => void;
  onStarted: (job: SpaceJob) => void;
  /** Show another review in its place: the same one with more in it. */
  onChange: (pop: SpacePop) => void;
}

function sameTitle(typed: string | undefined, title: string) {
  return Boolean(title) && (typed ?? "").trim().toLowerCase() === title.trim().toLowerCase();
}

/** The downloads a review offers to remove, each once however many seasons it holds. */
function offered(items: ReviewItem[]): HolderRow[] {
  const found = new Map<string, HolderRow>();
  for (const item of items) {
    for (const row of item.downloads ?? []) {
      if (row.action === "remove" && !found.has(row.key)) found.set(row.key, row);
    }
  }
  return [...found.values()];
}

/**
 * Whether a ticked download takes its files with it. One whose files another
 * torrent also seeds, or another download has hard links to, only does once
 * every one of those is ticked too.
 */
function filesGo(row: HolderRow, going: Set<string>): boolean {
  return (
    going.has(row.key) &&
    (row.shared_keys ?? []).every((key) => going.has(key)) &&
    (row.linked_keys ?? []).every((key) => going.has(key))
  );
}

/** What ticking these downloads frees on top of the seasons themselves. */
function freedWith(holders: HolderRow[], going: Set<string>): number {
  return holders.filter((row) => filesGo(row, going)).reduce((sum, row) => sum + row.bytes, 0);
}

/** What happens to one download that holds a season, as ticked right now. */
function holderWords(
  row: HolderRow,
  offer: boolean,
  on: boolean,
  othersLeft: number,
  linksLeft: number
): string {
  if (!offer) return row.why || "Kept.";
  if (row.only_history) {
    return on
      ? "Taken off SABnzbd's history with it. Nothing of it is left on the remote server."
      : "Only its line in SABnzbd's history is left. Stays unless ticked.";
  }
  if (row.only_history === false) {
    return on
      ? `Its leftover folder is deleted and it is taken off SABnzbd's history, freeing ${formatSize(row.bytes)}.`
      : "Its files moved into the library, but a folder of leftovers is still in SABnzbd's. Stays unless ticked.";
  }
  if (!on) return "Holds its files. Stays unless ticked.";
  const links = linksLeft
    ? `${
        linksLeft === 1 ? "One other download has" : `${linksLeft} other downloads have`
      } hard links to its files, so the space is freed when ${
        linksLeft === 1 ? "it goes" : "they go"
      } too.`
    : "";
  if (othersLeft) {
    return `Taken off its client with the season. Its files stay: ${
      othersLeft === 1 ? "one other torrent on them is" : `${othersLeft} other torrents on them are`
    } not being removed.${links ? ` ${links}` : ""}`;
  }
  if (links) return `Taken off its client with the season. ${links}`;
  const kept = row.linked_kept
    ? ` ${
        row.linked_kept === 1
          ? "A download that is kept has"
          : `${row.linked_kept} downloads that are kept have`
      } hard links to its files, so that space stays.`
    : "";
  return (
    (row.bytes ? `Removed with it, frees ${formatSize(row.bytes)}.` : "Removed with it.") + kept
  );
}

/**
 * What stops seeding when the ticked downloads go with their seasons. A
 * download can hold files of several seasons, so each season's own part is
 * counted, and never more than that season has seeding.
 */
function released(items: ReviewItem[], going: Set<string>): number {
  let total = 0;
  for (const item of items) {
    const held = (item.downloads ?? [])
      .filter((row) => row.action === "remove" && filesGo(row, going))
      .reduce((sum, row) => sum + row.held_bytes, 0);
    total += Math.min(item.seeding_bytes ?? 0, held);
  }
  return total;
}

/* ------------------------------------------------------------------ review */

/** Deleted items whose size was never read: the remote server did not answer. */
function unmeasured(job: SpaceJob) {
  return job.items.filter((item) => item.status === "deleted" && item.freed_known === false).length;
}

/** What a finished run freed, without claiming a figure it does not have. */
function freedWords(job: SpaceJob) {
  const unknown = unmeasured(job);
  if (!unknown) return `Freed ${formatSize(job.freed_bytes)}`;
  const deleted = job.items.filter((item) => item.status === "deleted").length;
  return unknown === deleted
    ? `Deleted ${deleted}`
    : `Freed at least ${formatSize(job.freed_bytes)}`;
}

function reviewLine(item: ReviewItem): { text: string; stopped: boolean } {
  if (item.gone) return { text: "Already gone from the remote server.", stopped: true };
  if (item.stop) return { text: item.stop, stopped: true };
  return { text: item.does, stopped: false };
}

function Review({
  keys,
  disk,
  onClose,
  onStarted,
}: {
  keys: string[];
  disk: StorageDisk | undefined;
  onClose: () => void;
  onStarted: (job: SpaceJob) => void;
}) {
  const review = useSpaceReview();
  const start = useSpaceDelete();
  const rename = useSpaceRename();
  const [typed, setTyped] = useState<Record<string, string>>({});
  // The downloads that go with their seasons, each ticked by hand (2.4.4).
  // None until the admin ticks one: removing a download stops its seeding.
  const [ticked, setTicked] = useState<Set<string>>(() => new Set());
  const [password, setPassword] = useState("");
  const [refused, setRefused] = useState<{ text: string; password: boolean } | null>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const firstGate = useRef<HTMLInputElement>(null);
  const asked = useRef(false);

  const { mutate: ask } = review;
  useEffect(() => {
    if (asked.current) return;
    asked.current = true;
    ask(keys);
  }, [ask, keys]);

  const data: SpaceReview | undefined = review.data;
  useEffect(() => {
    if (!data) return;
    (firstGate.current ?? passwordRef.current)?.focus({ preventScroll: true });
  }, [data]);

  if (review.isError) {
    return (
      <>
        <div className="pop-body">
          <div>
            <Dialog.Title render={<h2 />}>Could not check these</Dialog.Title>
            <p className="sub">
              {errorText(review.error, "The server did not answer. Nothing was deleted.")}
            </p>
          </div>
        </div>
        <div className="pop-foot">
          <div className="foot-row">
            <p className="fine">Nothing was deleted or unmonitored.</p>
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
            Asking Sonarr and Radarr again and comparing each file with the media server. This can
            take up to a minute for a long list.
          </p>
        </div>
        <p className="loading" role="status">
          <IconRefresh className="ico spin" aria-hidden />
          Checking {keys.length} {keys.length === 1 ? "item" : "items"}, file by file…
        </p>
      </div>
    );
  }

  const can = data.items.filter((item) => !item.stop && !item.gone);
  const gated = can.filter((item) => item.state !== "clear");
  const gatesOk = gated.every((item) => sameTitle(typed[item.key], item.title));
  const holders = offered(can);
  const held = can.some((item) => (item.downloads ?? []).length > 0);
  // What is ticked and still on offer: a second read can take a row away.
  const going = new Set(holders.filter((row) => ticked.has(row.key)).map((row) => row.key));
  const also = going.size > 0;
  const allOn = holders.length > 0 && going.size === holders.length;
  const extra = freedWith(holders, going);
  const extraAll = freedWith(holders, new Set(holders.map((row) => row.key)));
  // Usenet jobs with nothing left on the disk: only their lines in SABnzbd's history go.
  const historyOnly = holders.length > 0 && holders.every((row) => row.only_history === true);
  const unheld = also ? released(can, going) : 0;
  const tick = (key: string, on: boolean) =>
    setTicked((now) => {
      const next = new Set(now);
      if (on) next.add(key);
      else next.delete(key);
      return next;
    });
  const freesNow = data.totals.frees_bytes + extra;
  const stillSeeding = Math.max(0, data.totals.seeding_bytes - unheld);
  const after = percentAfter(disk, freesNow);
  const ready =
    can.length > 0 &&
    gatesOk &&
    password.length > 0 &&
    !start.isPending &&
    !rename.isPending &&
    !review.isPending;
  const left = data.items.length - can.length;

  /** Rename what Sonarr has titles for, then check everything again. */
  const renameFirst = (item: ReviewItem) => {
    rename.mutate(item.key, {
      onSuccess: (result) => {
        if (result.rehearsal) {
          toast.message(result.message);
          return;
        }
        toast.success(result.message);
        setTyped((now) => {
          const rest = { ...now };
          delete rest[item.key];
          return rest;
        });
        review.mutate(keys);
      },
      onError: (error) =>
        toast.error(errorText(error, "The rename did not start. Nothing was renamed.")),
    });
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    setRefused(null);
    start.mutate(
      {
        items: can.map((item) => item.key),
        typed,
        seen: Object.fromEntries(can.map((item) => [item.key, item.seen])),
        downloads: also
          ? Object.fromEntries(
              can.map((item) => [
                item.key,
                (item.downloads ?? [])
                  .filter((row) => row.action === "remove" && going.has(row.key))
                  .map((row) => row.key),
              ])
            )
          : undefined,
        password,
      },
      {
        onSuccess: onStarted,
        onError: (error) => {
          const code = (error as { response?: { data?: { code?: string } } })?.response?.data?.code;
          const wrong = code === "INVALID_CREDENTIALS" || code === "TOO_MANY_ATTEMPTS";
          if (code === "REVIEW_CHANGED") {
            // Something changed after this review was read. Show it as it is
            // now, and ask for the titles again: they confirmed the old one.
            // The downloads may be other ones now, so their ticks go too.
            setTyped({});
            setTicked(new Set());
            review.mutate(keys);
          }
          setRefused({
            text: errorText(error, "The server did not answer. Nothing was deleted."),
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
              ? `Delete ${can.length} from the remote server`
              : "Nothing here can be deleted right now"}
          </Dialog.Title>
          <p className="sub">
            The media server's copy is never touched. A remote delete cannot be undone.
          </p>
        </div>

        {data.rehearsal && (
          <p className="testnote">
            <IconFlask className="ico" aria-hidden />
            Test mode: this run is a rehearsal. It makes every check and records what it would do.
            Nothing is deleted or unmonitored.
          </p>
        )}

        <div className="figs">
          <div className="fig ok">
            <span>Frees now</span>
            <b>{formatSize(freesNow)}</b>
            {!data.totals.seeding_known && <small>counts every file, see below</small>}
            {also && (
              <small>
                with {going.size} {going.size === 1 ? "download" : "downloads"}
              </small>
            )}
          </div>
          <div className="fig">
            <span>Still seeding</span>
            <b>{data.totals.seeding_known ? formatSize(stillSeeding) : "Not read"}</b>
            <small>frees when its download goes</small>
          </div>
          <div className="fig">
            <span>Remote disk after</span>
            <b>{after == null ? "—" : `${after.toFixed(1)}%`}</b>
            <small>
              {disk?.percent == null ? "no reading yet" : `now ${disk.percent.toFixed(1)}%`}
            </small>
          </div>
        </div>

        {data.seeding_unread && (
          <p className="fine">
            What is still seeding could not be read: {data.seeding_unread} “Frees now” counts every
            file, so the real figure can be lower.
          </p>
        )}

        <div>
          <h3>What happens to each</h3>
          <ul className="what">
            {data.items.map((item) => {
              const line = reviewLine(item);
              return (
                <li key={item.key} className={cn(line.stopped && "stopped halted")}>
                  <b>{item.label}</b>
                  <span className="does">{line.text}</span>
                  {!line.stopped && item.titles && !item.titles.hold && item.titles.text && (
                    <span className="does">{item.titles.text}</span>
                  )}
                  {line.stopped ? (
                    <span className="run halt">
                      <IconAlertTriangle className="ico" aria-hidden />
                      Left alone
                    </span>
                  ) : (
                    <span className="sz">
                      {formatSize(item.frees_bytes)}
                      {item.seeding_bytes ? (
                        <span>+ {formatSize(item.seeding_bytes)} seeding</span>
                      ) : null}
                    </span>
                  )}
                  {!line.stopped && (item.downloads ?? []).length > 0 && (
                    <ul className="held">
                      {(item.downloads ?? []).map((row) => {
                        const offer = row.action === "remove";
                        const on = offer && going.has(row.key);
                        const others = (row.shared_keys ?? []).filter((key) => !going.has(key));
                        const links = (row.linked_keys ?? []).filter((key) => !going.has(key));
                        const seeding = seedingWords({
                          seeding: row.seeding ?? null,
                          up_speed: row.up_speed ?? 0,
                        });
                        const live = uploadingNow(row);
                        const Row = offer ? "label" : "span";
                        return (
                          <li key={row.key} className={cn(!offer && "keep", on && "on")}>
                            <Row className="row">
                              {offer ? (
                                <input
                                  type="checkbox"
                                  checked={on}
                                  onChange={(event) => tick(row.key, event.target.checked)}
                                />
                              ) : (
                                <IconLock className="ico lock" aria-hidden />
                              )}
                              <span className="t">
                                <span className="n">{row.name}</span>
                                <span className="w">
                                  {[row.client_name, torrentRecord(row)]
                                    .filter(Boolean)
                                    .join(" · ")}
                                  {seeding && (
                                    <>
                                      {" · "}
                                      <span className={cn("sd", live && "active")}>
                                        {live && <IconArrowUp className="ico" aria-hidden />}
                                        {seeding}
                                      </span>
                                    </>
                                  )}
                                </span>
                                <span className="w">
                                  {holderWords(row, offer, on, others.length, links.length)}
                                </span>
                              </span>
                              {row.kind === "torrent" && <PrivacyMark item={row} />}
                            </Row>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </li>
              );
            })}
          </ul>
        </div>

        {holders.length > 0 && (
          <label className={cn("also", also && "on")}>
            <input
              type="checkbox"
              checked={allOn}
              ref={(box) => {
                if (box) box.indeterminate = also && !allOn;
              }}
              onChange={(event) =>
                setTicked(event.target.checked ? new Set(holders.map((row) => row.key)) : new Set())
              }
            />
            <span>
              {historyOnly ? (
                <>
                  <b>
                    {holders.length === 1
                      ? "Also take its usenet job off SABnzbd's history"
                      : `Also take all ${holders.length} usenet jobs off SABnzbd's history`}
                  </b>
                  <span>
                    {also
                      ? `${going.size} of ${holders.length} ticked. `
                      : holders.length > 1
                        ? "Or tick them one by one above. "
                        : ""}
                    {holders.length === 1
                      ? "Nothing of it is left on the remote server, so this frees no space. Only its line in SABnzbd's history goes"
                      : "Nothing of them is left on the remote server, so this frees no space. Only their lines in SABnzbd's history go"}
                    , after the season or film is confirmed gone.
                  </span>
                </>
              ) : (
                <>
                  <b>
                    {holders.length === 1
                      ? "Also remove the download that holds these files"
                      : `Also remove all ${holders.length} downloads that hold these files`}
                  </b>
                  <span>
                    {also
                      ? `${going.size} of ${holders.length} ticked, freeing ${formatSize(extra)} more. `
                      : `Frees ${formatSize(extraAll)} more. Or tick them one by one above. `}
                    Each is removed from its download client, with its files, after the season or
                    film is confirmed gone. Private-tracker torrents are never removed.
                  </span>
                </>
              )}
            </span>
          </label>
        )}
        {holders.length === 0 && held && (
          <p className="fine">
            The downloads holding these files are kept: each is from a private tracker, still in
            use, or shared with something outside this cleanup.
          </p>
        )}
        {data.downloads && !data.downloads.known && data.totals.seeding_bytes > 0 && (
          <p className="fine">
            Which downloads hold these files could not be said: {data.downloads.why} They stay on
            the remote server.
          </p>
        )}

        {gated.length > 0 && (
          <div className="caution">
            <p>
              <IconAlertTriangle className="ico" aria-hidden />
              {gated.length} of these {gated.length === 1 ? "is" : "are"} not clear to delete. You
              can still go ahead: type each title to confirm.
            </p>
            {gated.map((item, index) => {
              const id = `rs-gate-${index}`;
              return (
                <div className="gate" key={item.key}>
                  <span className="t">
                    {item.label}
                    <span className={cn("state", item.state)}>{STATE_LABEL[item.state]}</span>
                  </span>
                  <p className="r">
                    {item.warnings.length
                      ? item.warnings.map((warning) => warning.text).join(" ")
                      : item.why}
                  </p>
                  {item.titles && item.titles.ready > 0 && (
                    <div className="renames">
                      <ul>
                        {item.titles.renames.map((one) => (
                          <li key={one.old_name}>
                            <span className="old">{one.old_name}</span>
                            <span className="new">{one.new_name}</span>
                          </li>
                        ))}
                      </ul>
                      {item.titles.ready > item.titles.renames.length && (
                        <p className="r">
                          and {item.titles.ready - item.titles.renames.length} more.
                        </p>
                      )}
                      <button
                        type="button"
                        className="btn"
                        disabled={rename.isPending || start.isPending}
                        onClick={() => renameFirst(item)}
                      >
                        {rename.isPending && rename.variables === item.key
                          ? "Applying…"
                          : data.rehearsal
                            ? `Rehearse ${item.titles.ready} ${item.titles.ready === 1 ? "title" : "titles"}`
                            : `${applyLabel(item.titles.ready)} first`}
                      </button>
                      <p className="r">
                        Renames the files on the media server and Sonarr's copies, then checks
                        again. Undo is under Webhooks, Renames.
                      </p>
                    </div>
                  )}
                  <label htmlFor={id}>
                    {item.titles && item.titles.ready > 0 ? "Or type " : "Type "}
                    <code>{item.title}</code>
                    {item.titles && item.titles.ready > 0
                      ? " to delete without renaming"
                      : " to confirm"}
                  </label>
                  <input
                    ref={index === 0 ? firstGate : undefined}
                    id={id}
                    className={cn("field", sameTitle(typed[item.key], item.title) && "match")}
                    autoComplete="off"
                    spellCheck={false}
                    value={typed[item.key] ?? ""}
                    onChange={(event) =>
                      setTyped((now) => ({ ...now, [item.key]: event.target.value }))
                    }
                  />
                </div>
              );
            })}
          </div>
        )}

        <p className="fine">
          Right before each delete, DragonCP checks both disks again. If a sync, download or import
          has started for an item, that item is skipped and the rest carry on.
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
              <label htmlFor="rs-password">Your password</label>
              <input
                ref={passwordRef}
                id="rs-password"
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
                  : "Delete from remote server"}
            </button>
          </form>
        ) : (
          <div className="foot-row">
            <p className="fine">Nothing was deleted or unmonitored.</p>
            <button type="button" className="btn" onClick={onClose}>
              Close
            </button>
          </div>
        )}
      </div>
    </>
  );
}

/* --------------------------------------------------------------------- run */

function RunRow({ item, downloads }: { item: JobItem; downloads: boolean }) {
  const steps: readonly string[] = downloads ? DOWNLOAD_RUN_STEPS : RUN_STEPS;
  let tag = <span className="run">Waiting</span>;
  if (item.status === "running") {
    tag = (
      <span className="run">
        <IconRefresh className="ico spin" aria-hidden />
        {steps[item.step ?? 0] ?? steps[0]}
      </span>
    );
  } else if (item.status === "deleted") {
    tag = (
      <span className="run ok">
        <IconCheck className="ico" aria-hidden />
        {downloads ? "Removed" : "Deleted"}
      </span>
    );
  } else if (item.status === "rehearsed") {
    tag = (
      <span className="run ok">
        <IconFlask className="ico" aria-hidden />
        Rehearsed
      </span>
    );
  } else if (item.status === "skipped") {
    tag = (
      <span className="run halt">
        <IconAlertTriangle className="ico" aria-hidden />
        Skipped
      </span>
    );
  } else if (item.status === "failed") {
    tag = (
      <span className="run fail">
        <IconAlertTriangle className="ico" aria-hidden />
        Failed
      </span>
    );
  }
  return (
    <li className={cn(item.status === "skipped" && "halted", item.status === "failed" && "failed")}>
      <b>{item.label}</b>
      <span className="does">{item.message || " "}</span>
      {tag}
    </li>
  );
}

function Run({ jobId, onClose }: { jobId: string; onClose: () => void }) {
  const { data: job, isError } = useSpaceJob(jobId);
  const headRef = useRef<HTMLHeadingElement>(null);
  const over = job ? job.status !== "running" : false;

  useEffect(() => {
    if (over) headRef.current?.focus({ preventScroll: true });
  }, [over]);

  if (!job) {
    return (
      <div className="pop-body">
        <Dialog.Title render={<h2 />}>
          {isError ? "This run could not be read" : "Loading the run…"}
        </Dialog.Title>
      </div>
    );
  }

  const ofDownloads = job.kind === "downloads";
  const done = job.items.filter((item) => item.status !== "waiting" && item.status !== "running");
  const count = (status: JobItem["status"]) =>
    job.items.filter((item) => item.status === status).length;
  const rows = (
    <ul className="what">
      {job.items.map((item) => (
        <RunRow key={item.key} item={item} downloads={ofDownloads} />
      ))}
    </ul>
  );

  if (!over) {
    return (
      <>
        <div className="pop-body">
          <div>
            <Dialog.Title render={<h2 />}>
              {job.rehearsal
                ? "Rehearsing the delete"
                : ofDownloads
                  ? "Removing leftover downloads"
                  : "Deleting from the remote server"}
            </Dialog.Title>
            <p className="sub" aria-live="polite">
              {done.length} of {job.items.length} done. You can close this, it carries on in the
              background.
            </p>
          </div>
          <div className="progress">
            <i style={{ transform: `scaleX(${done.length / Math.max(1, job.items.length)})` }} />
          </div>
          {rows}
        </div>
        <div className="pop-foot">
          <div className="foot-row">
            <p className="fine">Every step is recorded in Activity.</p>
            <button type="button" className="btn" onClick={onClose}>
              Close
            </button>
          </div>
        </div>
      </>
    );
  }

  const deleted = count("deleted");
  const skipped = count("skipped");
  const failed = count("failed");
  const rehearsed = count("rehearsed");
  let title = ofDownloads ? "Nothing was removed" : "Nothing was deleted";
  if (job.status === "interrupted") title = "The run was cut short";
  else if (job.rehearsal) title = rehearsed ? "Rehearsal finished" : "Nothing would be deleted";
  else if (deleted) title = freedWords(job);

  const notes: string[] = [];
  if (job.status === "interrupted" || job.rehearsal) notes.push(job.message);
  const unknown = job.rehearsal ? 0 : unmeasured(job);
  if (unknown) {
    notes.push(
      `How much ${unknown === deleted ? "that" : `${unknown} of them`} freed could not be read: the remote server did not answer.`
    );
  }
  if (!job.rehearsal && job.remote_percent != null) {
    notes.push(`The remote server is now ${job.remote_percent.toFixed(1)}% full.`);
  }
  if (skipped) notes.push(`${skipped} skipped, see below.`);
  if (failed) notes.push(`${failed} failed, see below.`);
  const kept = job.items.find((item) => item.status === "deleted");

  return (
    <>
      <div className="pop-body">
        <div>
          <Dialog.Title render={<h2 ref={headRef} tabIndex={-1} />}>
            {!job.rehearsal && deleted > 0 && job.status === "done" && (
              <span className="okmark">
                <IconCheck className="ico" aria-hidden />
              </span>
            )}
            {title}
          </Dialog.Title>
          {notes.length > 0 && <p className="sub">{notes.filter(Boolean).join(" ")}</p>}
        </div>
        {rows}
        {kept && !job.rehearsal && (
          <div className="after">
            <h3>Where you will see this afterwards</h3>
            {!ofDownloads && (
              <div className="line">
                <b>Media index</b>
                <span>each file's history: “Deleted from the remote server”, with your name</span>
              </div>
            )}
            <div className="line">
              <b>Discord</b>
              <span>REMOTE CLEANUP · {freedWords(job).toLowerCase()}</span>
            </div>
            {ofDownloads ? (
              <div className="line">
                <b>Dashboard</b>
                <span>“Where the space went” updates after the next measurement</span>
              </div>
            ) : (
              <div className="line">
                <b>Sonarr and Radarr</b>
                <span>the season or film is unmonitored; a series itself stays monitored</span>
              </div>
            )}
          </div>
        )}
      </div>
      <div className="pop-foot">
        <div className="foot-row">
          <p className="fine">
            Recorded in Activity{job.actor_name ? ` under ${job.actor_name}` : ""}.
          </p>
          <button type="button" className="btn primary" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    </>
  );
}

/* ------------------------------------------------------------------- shell */

export function ReviewPop({ pop, disk, onClose, onStarted, onChange }: Props) {
  // Kept while the pop-up animates out, so it does not empty before it is gone.
  const [shown, setShown] = useState(pop);
  if (pop && pop !== shown) setShown(pop);
  const closeRef = useRef<HTMLButtonElement>(null);
  const part =
    shown?.kind === "job" ? `job:${shown.jobId}` : `${shown?.kind}:${shown?.keys.join("|")}`;

  return (
    <Dialog.Root
      open={pop !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Backdrop className="rs-backdrop" />
        <Dialog.Popup className="rs-pop" initialFocus={closeRef}>
          <div className="pop-top">
            <Dialog.Close ref={closeRef} className="btn quiet x" aria-label="Close">
              <IconX className="ico" aria-hidden />
            </Dialog.Close>
          </div>
          {shown?.kind === "review" && (
            <Review
              key={part}
              keys={shown.keys}
              disk={disk}
              onClose={onClose}
              onStarted={onStarted}
            />
          )}
          {shown?.kind === "downloads" && (
            <DownloadsReview
              key={part}
              keys={shown.keys}
              disk={disk}
              onClose={onClose}
              onStarted={onStarted}
              onAdd={(more) => onChange({ kind: "downloads", keys: [...shown.keys, ...more] })}
            />
          )}
          {shown?.kind === "job" && <Run key={part} jobId={shown.jobId} onClose={onClose} />}
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
