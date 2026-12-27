import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconCheck,
  IconClock,
  IconDownload,
  IconExternalLink,
  IconFlask,
  IconMovie,
  IconPlayerPause,
  IconRefresh,
  IconSearch,
  IconServer,
} from "@tabler/icons-react";
import { formatAgo, formatSize, useDisks } from "@/components/dashboard/disk-utils";
import { LeftoverDownloads } from "@/components/remote-space/leftover-downloads";
import { ReviewPop, type SpacePop } from "@/components/remote-space/review-pop";
import {
  LIBRARY_LABEL,
  STATE_LABEL,
  STATE_ORDER,
  smallPoster,
} from "@/components/remote-space/vocab";
import "@/components/remote-space/remote-space.css";
import { useRemoteSpace, useRemoteSpaceRefresh, useSeedingRead } from "@/hooks/useRemoteSpace";
import { errorText } from "@/lib/api-error";
import type { SpaceItem, SpaceJob, SpaceLibrary, SpaceState } from "@/lib/remote-space-types";
import { cn } from "@/lib/utils";
import { useSocket } from "@/hooks/useSocket";

/**
 * Remote space: every season and film on the remote server, what DragonCP
 * suggests for each, and the one place an admin can delete from there
 * (2.4.0, mockup approved 2026-12-08).
 *
 * Nothing is deleted from this page directly. Ticking rows only builds a
 * selection; the pop-up checks it again file by file, asks for the admin's
 * password, and the server runs the delete through Sonarr and Radarr.
 *
 * Two tabs since 2.4.1: the library (seasons and films), and the leftover
 * downloads in the download clients' folders. They share the pop-up and the
 * one-run-at-a-time rule.
 */

const PAGE = 50;

const STATE_ICON = {
  clear: IconCheck,
  airing: IconClock,
  notlocal: IconAlertTriangle,
  busy: IconPlayerPause,
} as const;

const CHIP_TONE: Record<SpaceState, string> = {
  clear: "ok",
  airing: "warn",
  notlocal: "bad",
  busy: "",
};

const LIBRARIES: ["all" | SpaceLibrary, string][] = [
  ["all", "All"],
  ["movies", "Movies"],
  ["tvshows", "TV"],
  ["anime", "Anime"],
];

function filesText(item: SpaceItem) {
  if (item.season_number == null) return "1 file";
  return `${item.files} ${item.files === 1 ? "episode" : "episodes"}`;
}

/** The poster Sonarr or Radarr shows for this title; a plain tile until it loads. */
function Thumb({ poster }: { poster: string }) {
  const small = smallPoster(poster);
  // 0: the small image. 1: the full one, when there is no small one. 2: none.
  const [stage, setStage] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const src = stage === 0 ? small : stage === 1 ? poster : "";
  return (
    <span className="thumb" aria-hidden>
      <span className="ph">
        <IconMovie className="ico" />
      </span>
      {src && (
        <img
          src={src}
          alt=""
          loading="lazy"
          decoding="async"
          referrerPolicy="no-referrer"
          className={cn(loaded && "ld")}
          onLoad={() => setLoaded(true)}
          onError={() => {
            setLoaded(false);
            setStage((now) => (now === 0 && small !== poster ? 1 : 2));
          }}
        />
      )}
    </span>
  );
}

export function RemoteSpacePage() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { tab: tabParam } = useSearch({ from: "/_authenticated/remote-space/" });
  const tab = tabParam === "downloads" ? "downloads" : "library";
  // Remounts the downloads tab after a run, which clears what was ticked.
  const [downloadsRound, setDownloadsRound] = useState(0);
  const space = useRemoteSpace();
  const refresh = useRemoteSpaceRefresh();
  const seeding = useSeedingRead();
  const { disks, warning, critical } = useDisks();
  const disk =
    disks.find((d) => d.kind === "remote" && !d.muted) ?? disks.find((d) => d.kind === "remote");

  const [query, setQuery] = useState("");
  const [library, setLibrary] = useState<"all" | SpaceLibrary>("all");
  const [filter, setFilter] = useState<"all" | SpaceState>("all");
  const [limit, setLimit] = useState(PAGE);
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const [pop, setPop] = useState<SpacePop | null>(null);

  const data = space.data;
  const max = data?.max_items ?? 60;

  const socket = useSocket();
  // A run that ends while its pop-up is closed still changes the list.
  useEffect(() => {
    if (!socket) return;
    const update = (job: SpaceJob) => {
      if (job?.status && job.status !== "running") {
        queryClient.invalidateQueries({ queryKey: ["remote-space"] });
        queryClient.invalidateQueries({ queryKey: ["downloads"] });
      }
    };
    socket.on("remote_space_job", update);
    return () => {
      socket.off("remote_space_job", update);
    };
  }, [queryClient, socket]);

  const stopped = useMemo(() => new Set((data?.stops ?? []).map((stop) => stop.service)), [data]);
  const canPick = (item: SpaceItem) => item.state !== "busy" && !stopped.has(item.service);

  const inLibrary = useMemo(
    () => (data?.items ?? []).filter((item) => library === "all" || item.library === library),
    [data, library]
  );
  const rows = useMemo(() => {
    const words = query.trim().toLowerCase();
    return inLibrary
      .filter((item) => filter === "all" || item.state === filter)
      .filter((item) => !words || `${item.title} ${item.what}`.toLowerCase().includes(words))
      .sort((a, b) => STATE_ORDER[a.state] - STATE_ORDER[b.state] || b.bytes - a.bytes);
  }, [inLibrary, filter, query]);
  const shown = rows.slice(0, limit);

  const byKey = useMemo(() => new Map((data?.items ?? []).map((item) => [item.key, item])), [data]);
  // What is ticked and still on the list: a refresh can take a row away.
  const pickedItems = [...picked].flatMap((key) => {
    const item = byKey.get(key);
    return item && canPick(item) ? [item] : [];
  });

  const full = () =>
    toast.message(`A run takes at most ${max} at a time`, {
      description: "Review and delete these first, then pick the next ones.",
    });

  const toggle = (item: SpaceItem, on: boolean) => {
    if (on && !picked.has(item.key) && pickedItems.length >= max) return full();
    setPicked((now) => {
      const next = new Set(now);
      if (on) next.add(item.key);
      else next.delete(item.key);
      return next;
    });
  };

  /** Tick these, largest first, as far as one run goes. */
  const tickMany = (items: SpaceItem[]) => {
    const next = new Set(pickedItems.map((item) => item.key));
    const wanted = items
      .filter((item) => canPick(item) && !next.has(item.key))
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

  const untickMany = (items: SpaceItem[]) =>
    setPicked((now) => {
      const next = new Set(now);
      for (const item of items) next.delete(item.key);
      return next;
    });

  const pickable = shown.filter(canPick);
  const allOn = pickable.length > 0 && pickable.every((item) => picked.has(item.key));
  const clearItems = (data?.items ?? []).filter((item) => item.state === "clear");

  const askAgain = () =>
    refresh.mutate(undefined, {
      onError: (error) => toast.error(errorText(error, "Sonarr and Radarr could not be asked.")),
    });

  const readSeeding = () =>
    seeding.mutate(undefined, {
      onSuccess: (read) =>
        toast.success(`Read the remote server: ${formatSize(read.seeding_bytes)} still seeding`),
      onError: (error) => toast.error(errorText(error, "The remote server could not be read.")),
    });

  const closePop = () => {
    const wasJob = pop?.kind === "job";
    setPop(null);
    if (wasJob) {
      setPicked(new Set());
      setDownloadsRound((round) => round + 1);
      queryClient.invalidateQueries({ queryKey: ["remote-space"] });
      queryClient.invalidateQueries({ queryKey: ["downloads"] });
      queryClient.invalidateQueries({ queryKey: ["storage"] });
    }
  };

  const started = (job: SpaceJob) => {
    queryClient.setQueryData(["remote-space-job", job.job_id], job);
    queryClient.invalidateQueries({ queryKey: ["remote-space"] });
    setPop({ kind: "job", jobId: job.job_id });
  };

  const percent = disk?.percent ?? null;
  const tone =
    percent == null ? "" : percent >= critical ? "crit" : percent >= warning ? "warn" : "";
  const frees = pickedItems.reduce((sum, item) => sum + item.frees_bytes, 0);
  const later = pickedItems.reduce((sum, item) => sum + (item.seeding_bytes ?? 0), 0);
  const warned = pickedItems.filter((item) => item.state !== "clear").length;
  const seedingRead = data?.seeding_read_at ?? null;
  const down = Object.values(data?.services ?? {}).filter((service) => !service.live);

  return (
    <div className="rs">
      <header>
        <h1>Remote space</h1>
        <p className="lede">
          What is taking room on the remote server, and what is safe to remove. The media server's
          copy is never touched. Nothing is deleted until you review it and enter your password.
        </p>
      </header>

      <div className="seg tabs" role="group" aria-label="What to look at">
        <button
          type="button"
          aria-pressed={tab === "library"}
          onClick={() => navigate({ to: "/remote-space", search: {} })}
        >
          Library
        </button>
        <button
          type="button"
          aria-pressed={tab === "downloads"}
          onClick={() => navigate({ to: "/remote-space", search: { tab: "downloads" } })}
        >
          Leftover downloads
        </button>
      </div>

      {data?.rehearsal && (
        <div className="note plain" role="status">
          <IconFlask className="ico" aria-hidden />
          <div>
            <b>Test mode: a run here is a rehearsal</b>
            <span>
              It makes every check and records what it would do. Nothing is deleted from the remote
              server, nothing is unmonitored, and no download is removed.
            </span>
          </div>
        </div>
      )}

      {data?.running_job && pop === null && (
        <div className="note plain" role="status">
          <IconRefresh className="ico spin" aria-hidden />
          <div>
            <b>A remote cleanup is running</b>
            <span>It carries on in the background. Another one can start when it is done.</span>
          </div>
          <button
            type="button"
            className="btn"
            onClick={() => setPop({ kind: "job", jobId: data.running_job as string })}
          >
            Show progress
          </button>
        </div>
      )}

      {tab === "downloads" ? (
        <LeftoverDownloads
          key={downloadsRound}
          popOpen={pop !== null}
          running={Boolean(data?.running_job)}
          onReview={(keys) => setPop({ kind: "downloads", keys })}
        />
      ) : (
        <>
          {(data?.stops ?? []).map((stop) => (
            <div className="note" role="status" key={`${stop.service}:${stop.kind}`}>
              <IconAlertTriangle className="ico" aria-hidden />
              <div>
                <b>{stop.title}</b>
                <span>{stop.text}</span>
              </div>
              <button type="button" className="btn" onClick={askAgain} disabled={refresh.isPending}>
                Check again
              </button>
            </div>
          ))}

          {down.map((service) => (
            <div className="note" role="status" key={service.name}>
              <IconAlertTriangle className="ico" aria-hidden />
              <div>
                <b>{service.message}</b>
                <span>
                  Nothing {service.name} manages is listed, so nothing of it can be deleted from
                  here.
                </span>
              </div>
              <button type="button" className="btn" onClick={askAgain} disabled={refresh.isPending}>
                Check again
              </button>
            </div>
          ))}

          <section className="sum" aria-label="Summary">
            <div className={cn("card", tone)}>
              <span className="lab">
                <IconServer className="ico" aria-hidden />
                Remote server disk
              </span>
              {percent == null ? (
                <>
                  <span className="big">No reading yet</span>
                  <p>The storage check reads the remote server every 15 minutes.</p>
                </>
              ) : (
                <>
                  <span className="big">
                    {percent.toFixed(1)}%<small>full</small>
                  </span>
                  <div
                    className="meter"
                    role="img"
                    aria-label={`${percent.toFixed(1)} percent full. Warning at ${warning}, critical at ${critical}.`}
                  >
                    <i
                      className={cn(
                        percent >= critical ? "" : percent >= warning ? "warn" : "fine"
                      )}
                      style={{ "--f": `${Math.min(100, percent)}%` } as React.CSSProperties}
                    />
                    <s style={{ left: `${warning}%` }} />
                    <s style={{ left: `${critical}%` }} />
                  </div>
                  <div className="meter-key">
                    <span>
                      {formatSize(disk?.free_bytes)} free of {formatSize(disk?.total_bytes)}
                    </span>
                    <span>
                      marks: {warning}% and {critical}%
                    </span>
                  </div>
                </>
              )}
            </div>

            <div className="card ok">
              <span className="lab">
                <IconCheck className="ico" aria-hidden />
                Clear to delete
              </span>
              <span className="big">
                {data ? formatSize(data.clear.frees_bytes) : "—"}
                <small>
                  {data ? `in ${data.clear.count} seasons and films` : "asking Sonarr and Radarr"}
                </small>
              </span>
              <p>Already on the media server, the season is over, nothing is running.</p>
              <button
                type="button"
                className="btn"
                disabled={!clearItems.some(canPick)}
                onClick={() => tickMany(clearItems)}
              >
                {clearItems.length > max ? `Tick the largest ${max}` : "Tick all of these"}
              </button>
            </div>

            <div className="card">
              <span className="lab">
                <IconDownload className="ico" aria-hidden />
                Still seeding
              </span>
              {seedingRead ? (
                <>
                  <span className="big">
                    {formatSize(data?.clear.seeding_bytes ?? 0)}
                    <small>more frees later</small>
                  </span>
                  <p>
                    A download still holds these files. The review lists which, and can remove the
                    public ones in the same run. Read {formatAgo(data?.seeding_age_seconds)}.
                  </p>
                </>
              ) : !data ? (
                <span className="big">—</span>
              ) : (
                <>
                  <span className="big">Not read yet</span>
                  <p>
                    Until the remote server is read once, “Frees now” counts every file, even ones a
                    torrent still holds. The review reads the files you pick either way.
                  </p>
                </>
              )}
              <button
                type="button"
                className="btn"
                onClick={readSeeding}
                disabled={seeding.isPending}
              >
                <IconRefresh className={cn("ico", seeding.isPending && "spin")} aria-hidden />
                {seeding.isPending
                  ? "Reading the remote server…"
                  : seedingRead || !data
                    ? "Read again"
                    : "Read the remote server"}
              </button>
            </div>
          </section>

          <div className="toolbar">
            <label className="search">
              <IconSearch className="ico" aria-hidden />
              <span className="sr">Search</span>
              <input
                type="search"
                placeholder="Search a title"
                autoComplete="off"
                value={query}
                onChange={(event) => {
                  setQuery(event.target.value);
                  setLimit(PAGE);
                }}
              />
            </label>
            <div className="seg" role="group" aria-label="Library">
              {LIBRARIES.map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  aria-pressed={library === key}
                  onClick={() => {
                    setLibrary(key);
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
              disabled={refresh.isPending || space.isLoading}
            >
              <IconRefresh className={cn("ico", refresh.isPending && "spin")} aria-hidden />
              {refresh.isPending ? "Asking Sonarr and Radarr…" : "Refresh the list"}
            </button>
          </div>

          <div className="chips" role="group" aria-label="Show">
            {(["all", "clear", "airing", "notlocal", "busy"] as const).map((key) => (
              <button
                key={key}
                type="button"
                className={cn("chip", key !== "all" && CHIP_TONE[key])}
                aria-pressed={filter === key}
                onClick={() => {
                  setFilter(key);
                  setLimit(PAGE);
                }}
              >
                {key === "all" ? "Everything" : STATE_LABEL[key]}
                <span className="c">
                  {key === "all"
                    ? inLibrary.length
                    : inLibrary.filter((item) => item.state === key).length}
                </span>
              </button>
            ))}
          </div>

          <section aria-label="Seasons and films on the remote server">
            {space.isLoading ? (
              <div className="list" role="status" aria-label="Asking Sonarr and Radarr">
                <div className="lhead">
                  <span />
                  <span className="name">
                    Asking Sonarr and Radarr what is on the remote server…
                  </span>
                </div>
                {Array.from({ length: 6 }, (_, index) => (
                  <div className="skel" key={index} />
                ))}
              </div>
            ) : space.isError ? (
              <div className="empty">
                <b>The list could not be read</b>
                {errorText(space.error, "The server did not answer.")}
                <div className="more" style={{ marginTop: "0.75rem" }}>
                  <button type="button" className="btn" onClick={() => space.refetch()}>
                    Try again
                  </button>
                </div>
              </div>
            ) : rows.length === 0 ? (
              <div className="empty">
                <b>Nothing here</b>
                No season or film on the remote server matches this view.
              </div>
            ) : (
              <>
                <div className="list">
                  <div className="lhead">
                    <input
                      type="checkbox"
                      aria-label="Tick everything shown"
                      checked={allOn}
                      disabled={pickable.length === 0}
                      onChange={(event) =>
                        event.target.checked ? tickMany(pickable) : untickMany(pickable)
                      }
                    />
                    <span className="name">Season or film</span>
                    <span>What DragonCP suggests</span>
                    <span className="num">On the remote</span>
                    <span className="num">Frees now</span>
                  </div>
                  {shown.map((item) => {
                    const Icon = STATE_ICON[item.state];
                    const off = !canPick(item);
                    const on = picked.has(item.key) && !off;
                    return (
                      <label
                        key={item.key}
                        className={cn(
                          "item",
                          item.state === "busy" && "busy",
                          on && "on",
                          off && "off"
                        )}
                      >
                        <input
                          type="checkbox"
                          checked={on}
                          disabled={off}
                          aria-label={`${item.title} · ${item.what}`}
                          onChange={(event) => toggle(item, event.target.checked)}
                        />
                        <Thumb poster={item.poster} />
                        <span className="who">
                          <b>{item.title}</b>
                          <span className="meta">
                            <span>{item.what}</span>
                            <span>{filesText(item)}</span>
                            <span>{LIBRARY_LABEL[item.library] ?? item.library}</span>
                            {item.service_url ? (
                              <a
                                href={item.service_url}
                                target="_blank"
                                rel="noreferrer"
                                title={`Open this title in ${item.service}`}
                              >
                                {item.service}
                                <IconExternalLink className="ico" aria-hidden />
                              </a>
                            ) : (
                              <span>{item.service}</span>
                            )}
                            {!item.monitored && <span>already unmonitored</span>}
                            {item.tba > 0 && (
                              <span
                                className="tba"
                                title="The review asks Sonarr whether the real titles are ready"
                              >
                                {item.tba} still named TBA
                              </span>
                            )}
                          </span>
                        </span>
                        <span className="st">
                          <span className={cn("state", item.state)}>
                            <Icon className="ico" aria-hidden />
                            {STATE_LABEL[item.state]}
                          </span>
                          <span className="why">
                            {stopped.has(item.service) && item.state !== "busy"
                              ? `${item.why} Deletes are off for ${item.service}.`
                              : item.why}
                          </span>
                        </span>
                        <span className="num n1">
                          <span className="lbl">On the remote</span>
                          <b>{formatSize(item.bytes)}</b>
                        </span>
                        <span className="num n2">
                          <span className="lbl">Frees now</span>
                          <b>{formatSize(item.frees_bytes)}</b>
                          {item.seeding_bytes ? (
                            <span>{formatSize(item.seeding_bytes)} still seeding</span>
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
              className={cn("rs-pick", pickedItems.length > 0 && pop === null && "up")}
              role="region"
              aria-label="Picked"
            >
              <div className="tot">
                <b>
                  {pickedItems.length} picked · frees {formatSize(frees)} now
                </b>
                <span>
                  {later
                    ? `${formatSize(later)} more is held by downloads; the review lists them. `
                    : ""}
                  {warned
                    ? `${warned} not clear to delete, you will be asked to confirm.`
                    : "All clear to delete."}
                </span>
              </div>
              <div className="acts">
                <button type="button" className="btn quiet" onClick={() => setPicked(new Set())}>
                  Clear
                </button>
                <button
                  type="button"
                  className="btn danger"
                  disabled={Boolean(data?.running_job)}
                  onClick={() =>
                    setPop({ kind: "review", keys: pickedItems.map((item) => item.key) })
                  }
                >
                  {data?.rehearsal ? "Review and rehearse" : "Review and delete"}
                </button>
              </div>
            </div>,
            document.body
          )}
        </>
      )}

      <ReviewPop pop={pop} disk={disk} onClose={closePop} onStarted={started} onChange={setPop} />
    </div>
  );
}
