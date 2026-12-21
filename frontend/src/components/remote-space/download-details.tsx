import { Fragment, useRef, useState, type ReactNode } from "react";
import { Dialog } from "@base-ui/react/dialog";
import {
  IconAlertTriangle,
  IconArrowUp,
  IconCheck,
  IconLock,
  IconLockOpen,
  IconQuestionMark,
  IconRefresh,
  IconX,
} from "@tabler/icons-react";
import { formatSize } from "@/components/dashboard/disk-utils";
import { useDownloadDetails } from "@/hooks/useDownloads";
import { errorText } from "@/lib/api-error";
import type {
  DownloadDetails as Details,
  DownloadSibling,
  PrivacyBy,
  TrackerHealth,
} from "@/lib/downloads-types";
import { ago, dateTime } from "@/lib/time";
import { formatBytes, formatDuration } from "@/lib/units";
import { cn } from "@/lib/utils";
import { privacyLabel, privacyWords, seedingWords, torrentFacts, trackerLabel } from "./vocab";

/**
 * One download, opened from its row (2.4.4): how it seeds right now, how its
 * trackers answer, who says it is private, and every other torrent on the
 * same files.
 *
 * It only reads. Nothing is removed from here; a download that can be
 * removed is ticked, and goes through the same review as any other.
 */

const HEALTH_TONE: Record<TrackerHealth["state"], string> = {
  working: "ok",
  unregistered: "bad",
  down: "bad",
  waiting: "",
  none: "",
};

const TRACKER_STATE: Record<TrackerHealth["trackers"][number]["state"], string> = {
  working: "answers",
  failing: "does not answer",
  updating: "being asked",
  waiting: "not asked yet",
  off: "switched off",
};

export function PrivacyMark({
  item,
}: {
  item: { private: boolean | null; privacy_by?: PrivacyBy };
}) {
  const Icon =
    item.private === true ? IconLock : item.private === false ? IconLockOpen : IconQuestionMark;
  return (
    <span className={cn("priv", item.private !== false && "locked")}>
      <Icon className="ico" aria-hidden />
      {privacyLabel(item)}
      {item.privacy_by === "both" && <span className="by">· Prowlarr agrees</span>}
      {item.privacy_by === "prowlarr" && <span className="by">· by Prowlarr</span>}
    </span>
  );
}

function ratioText(ratio: number | null | undefined) {
  // qBittorrent answers -1 when nothing was downloaded through it.
  return ratio == null || ratio < 0 ? "—" : ratio.toFixed(2);
}

function Sibling({ row }: { row: DownloadSibling }) {
  return (
    <li>
      <b>{row.name}</b>
      <span className="does">{torrentFacts(row) || row.client_name}</span>
      <PrivacyMark item={row} />
    </li>
  );
}

function Body({ data, stale }: { data: Details; stale: boolean }) {
  const torrent = data.kind === "torrent";
  // What qBittorrent said this moment, over what the list remembers.
  const now = data.live ?? {
    client_state: data.client_state,
    seeding: data.seeding,
    up_speed: data.up_speed,
    uploaded_bytes: data.uploaded_bytes,
    ratio: data.ratio,
    seeding_seconds: data.seeding_seconds,
    seeds: -1,
    peers: -1,
    active_at: null,
  };
  const health = data.trackers;
  const locked = data.shared.filter((row) => row.private !== false).length;
  const where: ReactNode[] = [
    data.added_at && <span title={dateTime(data.added_at)}>Added {ago(data.added_at)}</span>,
    data.completed_at && (
      <span title={dateTime(data.completed_at)}>finished {ago(data.completed_at)}</span>
    ),
    data.linked_bytes ? `${formatSize(data.linked_bytes)} shared with the library` : "",
    data.can_pick ? `removing it frees ${formatSize(data.frees_bytes)}` : "",
    stale ? "reading again…" : "",
  ].filter(Boolean);
  return (
    <>
      <div>
        <Dialog.Title render={<h2 />}>{data.name}</Dialog.Title>
        <p className="sub">
          {[
            data.client_name || "No download client",
            data.category,
            data.files ? `${data.files} ${data.files === 1 ? "file" : "files"}` : "",
            `${formatSize(data.bytes)} on the remote server`,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
      </div>

      <div className={cn("verdict", data.can_pick && "can")}>
        <b>{data.can_pick ? "Can be removed" : "Kept"}</b>
        <span>{data.why}</span>
      </div>

      {torrent && (
        <>
          <div className="figs four">
            <div className={cn("fig", now.seeding === "active" && "ok")}>
              <span>Right now</span>
              <b>
                {now.seeding === "active" && <IconArrowUp className="ico" aria-hidden />}
                {now.seeding === "active"
                  ? seedingWords(now).replace("Seeding now · ", "")
                  : now.seeding === "idle"
                    ? "Idle"
                    : now.seeding === "stopped"
                      ? "Stopped"
                      : "Not seeding"}
              </b>
              <small>
                {now.seeding === "active"
                  ? "uploading to someone"
                  : now.seeding === "idle"
                    ? "offered, nobody is taking it"
                    : now.seeding === "stopped"
                      ? "stopped in qBittorrent"
                      : now.client_state || "not finished"}
              </small>
            </div>
            <div className="fig">
              <span>Uploaded</span>
              <b>{formatBytes(now.uploaded_bytes)}</b>
              <small>ratio {ratioText(now.ratio)}</small>
            </div>
            <div className="fig">
              <span>Seeded for</span>
              <b>{formatDuration(now.seeding_seconds) || "—"}</b>
              <small title={now.active_at ? dateTime(now.active_at) : undefined}>
                {now.active_at ? `last active ${ago(now.active_at)}` : "since it finished"}
              </small>
            </div>
            <div className="fig">
              <span>Others on it</span>
              <b>{now.seeds < 0 ? "—" : now.seeds}</b>
              <small>
                {now.seeds < 0
                  ? "qBittorrent did not say"
                  : `seeding · ${Math.max(0, now.peers)} downloading`}
              </small>
            </div>
          </div>
          {!data.live && (
            <p className="fine">
              qBittorrent did not answer just now. These are from the last time the list was read.
            </p>
          )}

          <div className="block">
            <h3>Tracker</h3>
            <div className="trk">
              <b>{trackerLabel(data) || "No tracker on record"}</b>
              {data.tracker_name && data.tracker && <span className="host">{data.tracker}</span>}
              <PrivacyMark item={data} />
            </div>
            <p className="fine">{privacyWords(data)}</p>
            {health && (
              <>
                <p className={cn("health", HEALTH_TONE[health.state])}>
                  {health.state === "working" ? (
                    <IconCheck className="ico" aria-hidden />
                  ) : health.state === "waiting" || health.state === "none" ? null : (
                    <IconAlertTriangle className="ico" aria-hidden />
                  )}
                  <span>{health.words}</span>
                </p>
                {health.count > 1 && (
                  <ul className="hosts">
                    {health.trackers.map((row, index) => (
                      <li key={`${row.host}:${index}`}>
                        <span>{row.name ? `${row.name} · ${row.host}` : row.host}</span>
                        <span className={cn("s", row.state)}>
                          {TRACKER_STATE[row.state]}
                          {row.message && row.state !== "working" ? `: ${row.message}` : ""}
                        </span>
                      </li>
                    ))}
                    {health.count > health.trackers.length && (
                      <li>
                        <span>and {health.count - health.trackers.length} more</span>
                        <span className="s" />
                      </li>
                    )}
                  </ul>
                )}
              </>
            )}
          </div>
        </>
      )}

      {data.shared.length > 0 && (
        <div className="block">
          <h3>
            {data.shared.length === 1
              ? "One other torrent seeds the same files"
              : `${data.shared.length} other torrents seed the same files`}
          </h3>
          <p className="fine">
            The files stay on the remote server until every torrent on them is removed.
            {locked > 0
              ? ` ${locked === 1 ? "One of them is" : `${locked} of them are`} kept, so these files stay.`
              : ""}
          </p>
          <ul className="what sibs">
            {data.shared.map((row) => (
              <Sibling key={row.key} row={row} />
            ))}
          </ul>
        </div>
      )}

      {(data.linked ?? []).length > 0 && (
        <div className="block">
          <h3>
            {data.linked?.length === 1
              ? "One other download has hard links to the same files"
              : `${data.linked?.length} other downloads have hard links to the same files`}
          </h3>
          <p className="fine">
            Each is in a folder of its own. The space is only freed once every one of them is
            removed.
          </p>
          <ul className="what sibs">
            {data.linked?.map((row) => (
              <Sibling key={row.key} row={row} />
            ))}
          </ul>
        </div>
      )}

      {data.used_by_count > 0 && (
        <div className="block">
          <h3>The library uses it</h3>
          <p className="fine">
            {data.used_by
              .map((one) =>
                one.season != null ? `${one.title} · Season ${one.season}` : one.title
              )
              .join(", ")}
            {data.used_by_count > data.used_by.length
              ? ` and ${data.used_by_count - data.used_by.length} more`
              : ""}
            .
          </p>
        </div>
      )}

      <div className="block">
        <h3>Where it is</h3>
        <p className="path">{data.path || "Not known"}</p>
        <p className="fine">
          {where.map((part, index) => (
            <Fragment key={index}>
              {index > 0 && " · "}
              {part}
            </Fragment>
          ))}
        </p>
      </div>
    </>
  );
}

interface Props {
  /** The download to show, or null when closed. */
  openKey: string | null;
  /** Every download ticked for the next review. */
  picked: ReadonlySet<string>;
  /** Tick or untick these. More than one when the whole group is taken. */
  onPick: (keys: string[], on: boolean) => void;
  onClose: () => void;
}

export function DownloadDetails({ openKey, picked, onPick, onClose }: Props) {
  // Kept while the pop-up animates out, so it does not empty before it is gone.
  const [shown, setShown] = useState(openKey);
  if (openKey && openKey !== shown) setShown(openKey);
  const closeRef = useRef<HTMLButtonElement>(null);
  const details = useDownloadDetails(shown, openKey !== null);
  const data = details.data;
  const on = data ? picked.has(data.key) : false;
  // The other torrents on its files that can go too: together they free the space.
  const others = data?.shared ?? [];
  const group = others.filter((row) => row.can_pick).map((row) => row.key);
  const groupOpen = group.some((key) => !picked.has(key));

  return (
    <Dialog.Root
      open={openKey !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Backdrop className="rs-backdrop" />
        <Dialog.Popup className="rs-pop details" initialFocus={closeRef}>
          <div className="pop-top">
            <Dialog.Close ref={closeRef} className="btn quiet x" aria-label="Close">
              <IconX className="ico" aria-hidden />
            </Dialog.Close>
          </div>
          <div className="pop-body">
            {data ? (
              <Body data={data} stale={details.isFetching} />
            ) : details.isError ? (
              <div>
                <Dialog.Title render={<h2 />}>Could not read it</Dialog.Title>
                <p className="sub">{errorText(details.error, "The server did not answer.")}</p>
              </div>
            ) : (
              <div>
                <Dialog.Title render={<h2 />}>Reading it…</Dialog.Title>
                <p className="sub">
                  <IconRefresh className="ico spin" aria-hidden /> Asking the download client about
                  this one.
                </p>
              </div>
            )}
          </div>
          <div className="pop-foot">
            <div className="foot-row">
              <p className="fine">
                {data?.can_pick
                  ? "Ticking it adds it to the review. Nothing is removed from here."
                  : "Nothing is removed from here."}
              </p>
              {data?.can_pick && groupOpen && (
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    onPick([data.key, ...group], true);
                    onClose();
                  }}
                >
                  {group.length === others.length
                    ? `Tick all ${group.length + 1} on these files`
                    : `Tick the ${group.length + 1} that can be removed`}
                </button>
              )}
              {data?.can_pick && (
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    onPick([data.key], !on);
                    onClose();
                  }}
                >
                  {on ? "Untick it" : "Tick it for review"}
                </button>
              )}
              <button type="button" className="btn primary" onClick={onClose}>
                Close
              </button>
            </div>
          </div>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
