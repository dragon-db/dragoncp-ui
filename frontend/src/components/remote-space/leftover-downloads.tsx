import { useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "@tanstack/react-router";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconArrowUp,
  IconCheck,
  IconClock,
  IconFolder,
  IconInfoCircle,
  IconLock,
  IconMagnet,
  IconMovie,
  IconNews,
  IconPlayerPause,
  IconQuestionMark,
  IconRefresh,
  IconRuler2,
  IconSearch,
  IconTrash,
} from "@tabler/icons-react";
import { formatAgo, formatSize } from "@/components/dashboard/disk-utils";
import { useDownloads, useDownloadsRefresh, useMeasure } from "@/hooks/useDownloads";
import { errorText } from "@/lib/api-error";
import type { DownloadItem, DownloadState } from "@/lib/downloads-types";
import { ago, dateTime } from "@/lib/time";
import { formatBytes, formatDuration } from "@/lib/units";
import { cn } from "@/lib/utils";
import { DownloadDetails, PrivacyMark } from "./download-details";
import { seedingWords, trackerLabel, uploadingNow } from "./vocab";

/**
 * Leftover downloads (2.4.1): every torrent, usenet job and loose folder in
 * the download clients' folders on the remote server, and what DragonCP makes
 * of each.
 *
 * Nothing is removed from this list directly. Ticking rows builds a
 * selection; the pop-up reads each one again on the remote server and asks
 * for the admin's password. A private-tracker torrent is listed and can never
 * be ticked.
 *
 * Since 2.4.4 a torrent's row also says where it comes from and what it is
 * doing: its tracker by name, private or public and who says so, what it has
 * uploaded, and whether it is seeding to someone right now. "Details" opens
 * the rest in a pop-up.
 */

const PAGE = 50;

/** The chips, in the order they are shown. "notjudged" folds two verdicts. */
type Show = "all" | "leftover" | "stuck" | "library" | "private" | "busy" | "notjudged";

const SHOW_LABEL: Record<Show, string> = {
  all: "Everything",
  leftover: "Leftover",
  stuck: "Stuck or failed",
  library: "Library uses it",
  private: "Private, kept",
  busy: "Busy",
  notjudged: "Not judged",
};

const SHOW_TONE: Record<Show, string> = {
  all: "",
  leftover: "ok",
  stuck: "bad",
  library: "",
  private: "",
  busy: "",
  notjudged: "warn",
};

const STATE_LABEL: Record<DownloadState, string> = {
  leftover: "Leftover",
  stuck: "Stuck or failed",
  library: "Library uses it",
  private: "Private, kept",
  unchecked: "Tracker not known",
  busy: "Busy",
  unread: "Could not be read",
};

/** The chip colours the Library tab already has, reused for these verdicts. */
const STATE_CLASS: Record<DownloadState, string> = {
  leftover: "clear",
  stuck: "notlocal",
  library: "busy",
  private: "busy",
  unchecked: "airing",
  busy: "busy",
  unread: "airing",
};

const STATE_ICON = {
  leftover: IconCheck,
  stuck: IconAlertTriangle,
  library: IconMovie,
  private: IconLock,
  unchecked: IconQuestionMark,
  busy: IconPlayerPause,
  unread: IconQuestionMark,
} as const;

const STATE_ORDER: Record<DownloadState, number> = {
  leftover: 0,
  stuck: 1,
  library: 2,
  private: 3,
  unchecked: 4,
  busy: 5,
  unread: 6,
};

const KIND_ICON = { torrent: IconMagnet, usenet: IconNews, folder: IconFolder } as const;

const CLIENTS: ["all" | "qbittorrent" | "sabnzbd" | "none", string][] = [
  ["all", "All"],
  ["qbittorrent", "qBittorrent"],
  ["sabnzbd", "SABnzbd"],
  ["none", "No client"],
];

function shows(item: DownloadItem, show: Show) {
  if (show === "all") return true;
  if (show === "notjudged") return item.state === "unread" || item.state === "unchecked";
  return item.state === show;
}

function ageText(days: number | null) {
  if (days == null) return "";
  if (days < 1) return "today";
  if (days < 60) return `${days} ${days === 1 ? "day" : "days"} old`;
  if (days < 730) return `${Math.round(days / 30)} months old`;
  return `${(days / 365).toFixed(1)} years old`;
}

/** "Just now", "3 min ago": the measurement's age, as a card's headline. */
function measuredWords(seconds: number | null) {
  const words = formatAgo(seconds) || "just now";
  return words.charAt(0).toUpperCase() + words.slice(1);
}

interface Props {
  /** True while the page's pop-up is open, so the selection bar steps aside. */
  popOpen: boolean;
  /** A run is in progress: another cannot start. */
  running: boolean;
  onReview: (keys: string[]) => void;
}

export function LeftoverDownloads({ popOpen, running, onReview }: Props) {
  const downloads = useDownloads();
  const refresh = useDownloadsRefresh();
  const measure = useMeasure();

  const [query, setQuery] = useState("");
  const [client, setClient] = useState<(typeof CLIENTS)[number][0]>("all");
  const [show, setShow] = useState<Show>("all");
  const [limit, setLimit] = useState(PAGE);
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const [detail, setDetail] = useState<string | null>(null);

  const data = downloads.data;
  const max = data?.max_items ?? 100;

  const ofClient = useMemo(
    () =>
      (data?.items ?? []).filter(
        (item) => client === "all" || (client === "none" ? !item.client : item.client === client)
      ),
    [data, client]
  );
  const rows = useMemo(() => {
    const words = query.trim().toLowerCase();
    return ofClient
      .filter((item) => shows(item, show))
      .filter(
        (item) =>
          !words ||
          `${item.name} ${item.category} ${item.tracker} ${item.tracker_name}`
            .toLowerCase()
            .includes(words)
      )
      .sort(
        (a, b) =>
          STATE_ORDER[a.state] - STATE_ORDER[b.state] ||
          b.frees_bytes - a.frees_bytes ||
          b.bytes - a.bytes
      );
  }, [ofClient, show, query]);
  const shown = rows.slice(0, limit);

  const byKey = useMemo(() => new Map((data?.items ?? []).map((item) => [item.key, item])), [data]);
  // What is ticked and can still be picked: a refresh can change a verdict.
  const pickedItems = [...picked].flatMap((key) => {
    const item = byKey.get(key);
    return item && item.can_pick ? [item] : [];
  });

  const toggle = (item: DownloadItem, on: boolean) => {
    if (on && !picked.has(item.key) && pickedItems.length >= max) {
      toast.message(`A run takes at most ${max} at a time`, {
        description: "Review and remove these first, then pick the next ones.",
      });
      return;
    }
    setPicked((now) => {
      const next = new Set(now);
      if (on) next.add(item.key);
      else next.delete(item.key);
      return next;
    });
  };

  /** Tick these, largest first, as far as one run goes. */
  const tickMany = (items: DownloadItem[]) => {
    const next = new Set(pickedItems.map((item) => item.key));
    const wanted = items
      .filter((item) => item.can_pick && !next.has(item.key))
      .sort((a, b) => b.frees_bytes - a.frees_bytes);
    let dropped = 0;
    for (const item of wanted) {
      if (next.size >= max) dropped += 1;
      else next.add(item.key);
    }
    setPicked(next);
    if (dropped) {
      toast.message(`Ticked the largest ${max}`, {
        description: `A run takes at most ${max} at a time. ${dropped} more can go in the next one.`,
      });
    }
  };

  const untickMany = (items: DownloadItem[]) =>
    setPicked((now) => {
      const next = new Set(now);
      for (const item of items) next.delete(item.key);
      return next;
    });

  const pickable = shown.filter((item) => item.can_pick);
  const allOn = pickable.length > 0 && pickable.every((item) => picked.has(item.key));
  const oldItems = (data?.items ?? []).filter((item) => item.old);
  const stuckItems = (data?.items ?? []).filter((item) => item.state === "stuck");

  const askAgain = () =>
    refresh.mutate(undefined, {
      onError: (error) => toast.error(errorText(error, "The download clients could not be asked.")),
    });

  const measureNow = () =>
    measure.mutate(undefined, {
      onSuccess: (result) => toast.message(result.message || "Measuring the remote server."),
      onError: (error) => toast.error(errorText(error, "The measurement did not start.")),
    });

  const clients = Object.values(data?.clients ?? {});
  const connected = clients.filter((one) => one.connected);
  const silent = connected.filter((one) => !one.live);
  const missing = clients.filter((one) => !one.connected);
  const frees = pickedItems.reduce((sum, item) => sum + item.frees_bytes, 0);
  const stuckPicked = pickedItems.filter((item) => item.state === "stuck").length;
  const days = data?.old.days ?? 90;

  return (
    <>
      {data && connected.length === 0 && (
        <div className="note plain" role="status">
          <IconMagnet className="ico" aria-hidden />
          <div>
            <b>No download client is connected</b>
            <span>
              Connect qBittorrent and SABnzbd in Integrations. Until then DragonCP cannot tell which
              downloads are still in use, so nothing is offered here.
            </span>
          </div>
          <Link className="btn" to="/integrations">
            Open Integrations
          </Link>
        </div>
      )}

      {data && connected.length > 0 && missing.length > 0 && (
        <div className="note plain" role="status">
          <IconMagnet className="ico" aria-hidden />
          <div>
            <b>{missing.map((one) => one.name).join(" and ")} is not connected</b>
            <span>Its downloads and folders are not listed.</span>
          </div>
          <Link className="btn" to="/integrations">
            Open Integrations
          </Link>
        </div>
      )}

      {silent.map((one) => (
        <div className="note" role="status" key={one.id}>
          <IconAlertTriangle className="ico" aria-hidden />
          <div>
            <b>{one.name} did not answer</b>
            <span>
              {one.message ? `${one.message}. ` : ""}Nothing in its folders is offered until it
              answers.
            </span>
          </div>
          <button type="button" className="btn" onClick={askAgain} disabled={refresh.isPending}>
            Check again
          </button>
        </div>
      ))}

      {(data?.health ?? [])
        .filter((one) => one.kind !== "down")
        .map((one) => (
          <div className="note" role="status" key={`${one.client}:${one.kind}`}>
            <IconAlertTriangle className="ico" aria-hidden />
            <div>
              <b>{one.title}</b>
              <span>{one.text}</span>
            </div>
            <span />
          </div>
        ))}

      {data?.measure_error && (
        <div className="note" role="status">
          <IconAlertTriangle className="ico" aria-hidden />
          <div>
            <b>The last measurement did not finish</b>
            <span>{data.measure_error}</span>
          </div>
          <span />
        </div>
      )}

      {(data?.unread_folders ?? []).length > 0 && (
        <div className="note" role="status">
          <IconAlertTriangle className="ico" aria-hidden />
          <div>
            <b>Part of the remote server could not be read</b>
            <span>
              Something in {(data?.unread_folders ?? []).join(" and ")} is closed to DragonCP.
              Nothing is offered for removal until a measurement can read all of it.
            </span>
          </div>
          <span />
        </div>
      )}

      {(data?.skipped_folders ?? []).length > 0 && (
        <div className="note plain" role="status">
          <IconFolder className="ico" aria-hidden />
          <div>
            <b>
              {data?.skipped_folders.length === 1
                ? "One download folder is left out"
                : `${data?.skipped_folders.length} download folders are left out`}
            </b>
            <span>
              {(data?.skipped_folders ?? []).map((one) => `${one.path}: ${one.why}`).join(" ")}
            </span>
          </div>
          <span />
        </div>
      )}

      <section className="sum" aria-label="Summary">
        <div className="card ok">
          <span className="lab">
            <IconTrash className="ico" aria-hidden />
            Leftover downloads
          </span>
          <span className="big">
            {data ? formatSize(data.removable.bytes) : "—"}
            <small>
              {data
                ? `in ${data.removable.count} ${data.removable.count === 1 ? "download" : "downloads"}`
                : "asking the download clients"}
            </small>
          </span>
          <p>
            No library file uses them and nothing is still handling them. Private-tracker torrents
            are never counted here.
          </p>
          <button
            type="button"
            className="btn"
            disabled={oldItems.length === 0}
            onClick={() => tickMany(oldItems)}
          >
            {!data
              ? `Pick the ones over ${days} days old`
              : oldItems.length
                ? `Pick the ones over ${days} days old · ${formatSize(data?.old.bytes ?? 0)}`
                : `None is over ${days} days old`}
          </button>
        </div>

        <div className="card">
          <span className="lab">
            <IconAlertTriangle className="ico" aria-hidden />
            Stuck or failed
          </span>
          <span className="big">
            {data ? formatSize(data.bytes.stuck) : "—"}
            <small>{data ? `in ${data.counts.stuck}` : ""}</small>
          </span>
          <p>
            Torrents in error or with nothing arriving for a week, failed usenet jobs, and downloads
            Sonarr or Radarr could not import.
          </p>
          <button
            type="button"
            className="btn"
            disabled={stuckItems.length === 0}
            onClick={() => {
              setShow("stuck");
              setLimit(PAGE);
            }}
          >
            Show them
          </button>
        </div>

        <div className="card">
          <span className="lab">
            <IconRuler2 className="ico" aria-hidden />
            Measured
          </span>
          {data?.measured_at ? (
            <>
              <span className="big">
                {measuredWords(data.measure_age_seconds)}
                <small>every 6 hours</small>
              </span>
              <p>
                One low-priority read of the library and download folders on the remote server. It
                says which files the library still shares with a download.
              </p>
            </>
          ) : !data ? (
            <span className="big">—</span>
          ) : (
            <>
              <span className="big">Not measured yet</span>
              <p>
                Until the remote folders are measured once, no download is called a leftover. The
                first measurement runs by itself a few minutes after a client is connected.
              </p>
            </>
          )}
          <button
            type="button"
            className="btn"
            onClick={measureNow}
            disabled={measure.isPending || data?.measuring || connected.length === 0}
          >
            <IconRefresh
              className={cn("ico", (measure.isPending || data?.measuring) && "spin")}
              aria-hidden
            />
            {data?.measuring ? "Measuring the remote server…" : "Measure now"}
          </button>
        </div>
      </section>

      <div className="toolbar">
        <label className="search">
          <IconSearch className="ico" aria-hidden />
          <span className="sr">Search</span>
          <input
            type="search"
            placeholder="Search a download"
            autoComplete="off"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setLimit(PAGE);
            }}
          />
        </label>
        <div className="seg" role="group" aria-label="Download client">
          {CLIENTS.map(([key, label]) => (
            <button
              key={key}
              type="button"
              aria-pressed={client === key}
              onClick={() => {
                setClient(key);
                setLimit(PAGE);
              }}
            >
              {label}
            </button>
          ))}
        </div>
        <span className="grow" />
        <button
          type="button"
          className="btn quiet"
          onClick={askAgain}
          disabled={refresh.isPending || downloads.isLoading}
        >
          <IconRefresh className={cn("ico", refresh.isPending && "spin")} aria-hidden />
          {refresh.isPending ? "Asking the download clients…" : "Refresh the list"}
        </button>
      </div>

      <div className="chips" role="group" aria-label="Show">
        {(Object.keys(SHOW_LABEL) as Show[]).map((key) => (
          <button
            key={key}
            type="button"
            className={cn("chip", SHOW_TONE[key])}
            aria-pressed={show === key}
            onClick={() => {
              setShow(key);
              setLimit(PAGE);
            }}
          >
            {SHOW_LABEL[key]}
            <span className="c">{ofClient.filter((item) => shows(item, key)).length}</span>
          </button>
        ))}
      </div>

      {data && connected.some((one) => one.id === "qbittorrent") && (
        <p className="hint">
          <IconLock className="ico" aria-hidden />
          {data.tracker_names.count > 0 ? (
            <span>
              Private or public comes from qBittorrent, checked against the{" "}
              {data.tracker_names.count} tracker sites Prowlarr lists
              {data.tracker_names.at && (
                <>
                  {" (read "}
                  <span title={dateTime(data.tracker_names.at)}>{ago(data.tracker_names.at)}</span>)
                </>
              )}
              . Prowlarr can only add a lock, never lift one.
            </span>
          ) : (
            "Private or public comes from qBittorrent alone. Connect Prowlarr in Integrations to check each tracker against its list too."
          )}
        </p>
      )}

      <section aria-label="Downloads on the remote server">
        {downloads.isLoading ? (
          <div className="list" role="status" aria-label="Asking the download clients">
            <div className="lhead">
              <span />
              <span className="name">Asking qBittorrent and SABnzbd what they hold…</span>
            </div>
            {Array.from({ length: 6 }, (_, index) => (
              <div className="skel" key={index} />
            ))}
          </div>
        ) : downloads.isError ? (
          <div className="empty">
            <b>The list could not be read</b>
            {errorText(downloads.error, "The server did not answer.")}
            <div className="more" style={{ marginTop: "0.75rem" }}>
              <button type="button" className="btn" onClick={() => downloads.refetch()}>
                Try again
              </button>
            </div>
          </div>
        ) : rows.length === 0 ? (
          <div className="empty">
            <b>Nothing here</b>
            {data?.items.length
              ? "No download on the remote server matches this view."
              : "No download is listed yet."}
          </div>
        ) : (
          <>
            <div className="list">
              <div className="lhead">
                <input
                  type="checkbox"
                  aria-label="Tick everything shown that can be removed"
                  checked={allOn}
                  disabled={pickable.length === 0}
                  onChange={(event) =>
                    event.target.checked ? tickMany(pickable) : untickMany(pickable)
                  }
                />
                <span className="name">Download</span>
                <span>What DragonCP makes of it</span>
                <span className="num">On the remote</span>
                <span className="num">Removing frees</span>
              </div>
              {shown.map((item) => {
                const Icon = STATE_ICON[item.state];
                const Kind = KIND_ICON[item.kind];
                const off = !item.can_pick;
                const on = picked.has(item.key) && !off;
                const age = ageText(item.age_days);
                const seeding = seedingWords(item);
                const live = uploadingNow(item);
                const seeded = formatDuration(item.seeding_seconds);
                const links =
                  item.linked_with > 0 ? (
                    <span>
                      {item.linked_with === 1
                        ? "1 other download has hard links to its files"
                        : `${item.linked_with} other downloads have hard links to its files`}
                    </span>
                  ) : null;
                return (
                  <label
                    key={item.key}
                    className={cn("item dl", off && "off kept", on && "on")}
                    title={off ? item.why : undefined}
                  >
                    <input
                      type="checkbox"
                      checked={on}
                      disabled={off}
                      aria-label={item.name}
                      onChange={(event) => toggle(item, event.target.checked)}
                    />
                    <span className="thumb kind" aria-hidden>
                      <span className="ph">
                        <Kind className="ico" />
                      </span>
                    </span>
                    <span className="who">
                      <b>{item.name}</b>
                      <span className="meta">
                        <span>{item.client_name || "No download client"}</span>
                        {item.category && <span>{item.category}</span>}
                        {item.files > 0 && (
                          <span>
                            {item.files} {item.files === 1 ? "file" : "files"}
                          </span>
                        )}
                        {age && (
                          <span>
                            <IconClock className="ico" aria-hidden /> {age}
                          </span>
                        )}
                        {item.kind !== "torrent" && links}
                      </span>
                      {item.kind === "torrent" && (
                        <span className="meta seed">
                          <PrivacyMark item={item} />
                          {trackerLabel(item) && <span>{trackerLabel(item)}</span>}
                          {item.ratio != null && item.ratio >= 0 && (
                            <span>ratio {item.ratio.toFixed(2)}</span>
                          )}
                          {item.uploaded_bytes != null && (
                            <span>uploaded {formatBytes(item.uploaded_bytes)}</span>
                          )}
                          {seeded && <span>seeded {seeded}</span>}
                          {seeding && (
                            <span className={cn("sd", live && "active")}>
                              {live && <IconArrowUp className="ico" aria-hidden />}
                              {seeding}
                            </span>
                          )}
                          {item.shared_with > 0 && (
                            <span>
                              {item.shared_with === 1
                                ? "1 other torrent on the same files"
                                : `${item.shared_with} other torrents on the same files`}
                            </span>
                          )}
                          {links}
                        </span>
                      )}
                    </span>
                    <span className="st">
                      <span className={cn("state", STATE_CLASS[item.state])}>
                        <Icon className="ico" aria-hidden />
                        {STATE_LABEL[item.state]}
                      </span>
                      <span className="why">{item.why}</span>
                      <button
                        type="button"
                        className="lnk"
                        onClick={(event) => {
                          // The row is one big tick box; this opens, it does not tick.
                          event.preventDefault();
                          event.stopPropagation();
                          setDetail(item.key);
                        }}
                      >
                        <IconInfoCircle className="ico" aria-hidden />
                        Details<span className="sr"> of {item.name}</span>
                      </button>
                    </span>
                    <span className="num n1">
                      <span className="lbl">On the remote</span>
                      <b>{formatSize(item.bytes)}</b>
                    </span>
                    <span className="num n2">
                      <span className="lbl">Removing frees</span>
                      <b>{item.can_pick ? formatSize(item.frees_bytes) : "—"}</b>
                      {item.can_pick && item.bytes > item.frees_bytes ? (
                        <span>{formatSize(item.bytes - item.frees_bytes)} shared, stays</span>
                      ) : null}
                    </span>
                  </label>
                );
              })}
            </div>
            {rows.length > shown.length && (
              <div className="more" style={{ marginTop: "0.875rem" }}>
                <button type="button" className="btn" onClick={() => setLimit(limit + PAGE)}>
                  Show {Math.min(PAGE, rows.length - shown.length)} more of{" "}
                  {rows.length - shown.length}
                </button>
              </div>
            )}
          </>
        )}
      </section>

      {createPortal(
        <div
          className={cn("rs-pick", pickedItems.length > 0 && !popOpen && !detail && "up")}
          role="region"
          aria-label="Picked"
        >
          <div className="tot">
            <b>
              {pickedItems.length} picked · frees {formatSize(frees)}
            </b>
            <span>
              {stuckPicked
                ? `${stuckPicked} stuck or failed. Each is read again before anything is removed.`
                : "Each is read again on the remote server before anything is removed."}
            </span>
          </div>
          <div className="acts">
            <button type="button" className="btn quiet" onClick={() => setPicked(new Set())}>
              Clear
            </button>
            <button
              type="button"
              className="btn danger"
              disabled={running}
              onClick={() => onReview(pickedItems.map((item) => item.key))}
            >
              {data?.rehearsal ? "Review and rehearse" : "Review and remove"}
            </button>
          </div>
        </div>,
        document.body
      )}

      <DownloadDetails
        openKey={detail}
        picked={picked}
        onPick={(keys, on) => {
          const items = keys.flatMap((key) => byKey.get(key) ?? []);
          if (on) tickMany(items);
          else untickMany(items);
        }}
        onClose={() => setDetail(null)}
      />
    </>
  );
}
