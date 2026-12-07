import type { ReactNode } from "react";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconCheck,
  IconChevronRight,
  IconPlayerStop,
  IconRefresh,
} from "@tabler/icons-react";
import { useFileIndex } from "@/hooks/useMediaFiles";
import { useTitleScan } from "@/hooks/useMediaTitles";
import { errorText } from "@/lib/api-error";
import {
  isCheck,
  isFill,
  type FileIndexStatus,
  type FileLibrary,
  type FilesOverview,
  type IndexResult,
} from "@/lib/media-file-types";
import { LIBRARY_LABEL, LIBRARY_ORDER, andList, plural, whenText } from "@/lib/media-index-format";
import { isFileTask } from "@/lib/media-index-tasks";
import type { TitleScan, TitlesOverview } from "@/lib/media-title-types";
import { cn } from "@/lib/utils";
import { LibIcon, Size } from "./bits";
import { useMediaIndex } from "./context";

/**
 * At a glance: titles, files, and the space they use, each split by library,
 * with the button that refreshes it. What each button does sits folded under it.
 */

const HOW = {
  scan: "Lists the show and film folders on the media server, asks Sonarr and Radarr which ones they know, and looks up the rest on TMDB. It opens no file and never contacts the remote server.",
  check:
    "Compares DragonCP's list with the disks. It reads no file contents and changes nothing. Whatever it finds shows up on this page, with a button to record it.",
  index:
    "Reads about 2 MB of each file from the media server's own disks: about 5 minutes for 5,000 files. It waits while a sync is copying.",
};

function Libs({ value }: { value: (library: FileLibrary) => ReactNode }) {
  return (
    <div className="libs">
      {LIBRARY_ORDER.map((library) => (
        <div className="lib" key={library}>
          <span className="n">{value(library)}</span>
          <span className="k">
            <LibIcon library={library} />
            {LIBRARY_LABEL[library]}
          </span>
        </div>
      ))}
    </div>
  );
}

function How({ label, children }: { label: string; children: ReactNode }) {
  return (
    <details className="how">
      <summary>
        <IconChevronRight className="ico" aria-hidden />
        {label}
      </summary>
      {children}
    </details>
  );
}

function Bar({ label, percent }: { label: string; percent: number | null }) {
  return (
    <div className="run" aria-live="polite">
      <p className="note">{label}</p>
      <div
        className={cn("progress", percent === null && "wait")}
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent ?? undefined}
      >
        <i style={percent === null ? undefined : { transform: `scaleX(${percent / 100})` }} />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ titles */

function lastScanText(scan: TitleScan): string | null {
  if (scan.running || !scan.finished_at) return null;
  if (scan.phase === "failed") return `The last scan failed: ${scan.error}`;
  const folders = scan.result?.folders;
  const tmdb = scan.result?.tmdb;
  const posters = scan.result?.posters;
  const parts: string[] = [];
  if (folders?.ok === false) parts.push(folders.reason ?? "the library folders could not be read");
  if (folders?.added) parts.push(`${plural(folders.added, "new folder")} added`);
  if (folders?.learned)
    parts.push(`${plural(folders.learned, "Sonarr or Radarr title")} found on disk`);
  if (folders?.forgotten) parts.push(`${plural(folders.forgotten, "folder")} gone`);
  if (tmdb?.matched) parts.push(`${tmdb.matched.toLocaleString()} matched on TMDB`);
  if (tmdb?.needs_pick) parts.push(`${tmdb.needs_pick.toLocaleString()} to pick`);
  if (tmdb?.split) parts.push(`${plural(tmdb.split, "folder")} with a show another folder has`);
  if (tmdb?.stopped) parts.push(`TMDB stopped: ${tmdb.stopped}`);
  if (tmdb?.skipped) parts.push(tmdb.skipped);
  if (posters?.found) parts.push(`${plural(posters.found, "poster")} found`);
  if (posters?.failed)
    parts.push(`${plural(posters.failed, "poster")} missed (the next scan tries again)`);
  return `The last scan: ${parts.length ? parts.join(", ") : "nothing new"}.`;
}

function scanLabel(scan: TitleScan): { label: string; percent: number | null } {
  const total = scan.total ?? 0;
  const done = scan.done ?? 0;
  const of = `${done.toLocaleString()} of ${total.toLocaleString()}`;
  const percent = total ? Math.round((done / total) * 100) : 0;
  switch (scan.phase) {
    case "tmdb":
      return { label: `Asking TMDB: ${of}`, percent };
    case "posters":
      return { label: `Finding posters on TMDB: ${of}`, percent };
    case "posters-again":
      return { label: `Trying missed posters again: ${of}`, percent };
    case "catalogues":
      return { label: "Reading Sonarr's and Radarr's title lists…", percent: null };
    default:
      return { label: "Listing the library folders…", percent: null };
  }
}

function TitlesCard({ data }: { data: TitlesOverview | undefined }) {
  const scan = useTitleScan();
  const summary = data?.summary;
  const running = Boolean(data?.scan.running) || scan.isPending;
  const toSort =
    (summary?.tmdb.needs_pick ?? 0) + (summary?.tmdb.waiting ?? 0) + (summary?.tmdb.split ?? 0);
  const last = data ? lastScanText(data.scan) : null;
  const start = () =>
    scan.mutate(undefined, {
      onSuccess: (result) => {
        if (!result.started) toast.info("A scan is already running.");
      },
      onError: (error) => toast.error(errorText(error, "Could not start the scan.")),
    });

  return (
    <div className="gcard">
      <div className="top">
        <div>
          <div className="big">{summary ? summary.total.toLocaleString() : "–"}</div>
          <div className="label">Shows and films</div>
        </div>
        {summary &&
          (summary.total === 0 ? (
            <span className="state">Not scanned yet</span>
          ) : toSort > 0 ? (
            <span className="state warn">
              <IconAlertTriangle className="ico" aria-hidden />
              {toSort.toLocaleString()} to sort out
            </span>
          ) : (
            <span className="state ok">
              <IconCheck className="ico" aria-hidden />
              {summary.tmdb.none > 0 ? "All sorted out" : "All matched on TMDB"}
            </span>
          ))}
      </div>
      <Libs value={(library) => (summary?.by_type[library] ?? 0).toLocaleString()} />
      {data?.scan.running && <Bar {...scanLabel(data.scan)} />}
      {data && !data.tmdb_key && (
        <p className="refused">
          <IconAlertTriangle className="ico" aria-hidden />
          No TMDB key is set, so only Sonarr and Radarr titles get a TMDB id. Add one on Sonarr's
          Connection tab in Integrations.
        </p>
      )}
      <div className="foot">
        <span>
          {data?.scan.finished_at
            ? `Last scan ${whenText(data.scan.finished_at)}`
            : data
              ? "Not scanned yet"
              : ""}
        </span>
        <button
          type="button"
          className="btn"
          onClick={() => !running && start()}
          disabled={!data}
          aria-busy={running || undefined}
          aria-disabled={running || undefined}
        >
          <IconRefresh className={cn("ico", running && "spin")} aria-hidden />
          {running ? "Scanning…" : "Scan folders"}
        </button>
      </div>
      <How label="What does Scan folders do?">
        <p>{HOW.scan}</p>
        {last && <p>{last}</p>}
      </How>
    </div>
  );
}

/* ------------------------------------------------------------------ files */

function checkText(result: IndexResult | null | undefined): string | null {
  if (!result) return null;
  const parts: string[] = [];
  for (const library of LIBRARY_ORDER) {
    const outcome = result.libraries[library];
    if (!outcome) continue;
    const name = LIBRARY_LABEL[library];
    if (isFill(outcome)) {
      let text = `${name} ${outcome.added.toLocaleString()} added`;
      if (outcome.unreadable) text += `, ${outcome.unreadable.toLocaleString()} could not be read`;
      if (!outcome.complete) text += " (stopped part way)";
      parts.push(text);
    } else if (isCheck(outcome)) {
      const found: string[] = [];
      if (outcome.moved) found.push(`${outcome.moved.toLocaleString()} moved`);
      if (outcome.new) found.push(`${outcome.new.toLocaleString()} new`);
      if (outcome.missing) found.push(`${outcome.missing.toLocaleString()} gone`);
      if (outcome.changed) found.push(`${outcome.changed.toLocaleString()} changed`);
      parts.push(`${name} ${found.length ? found.join(", ") : "matches the disk"}`);
    } else {
      parts.push(`${name}: ${outcome.skipped.toLowerCase()}`);
    }
  }
  if (result.stopped) parts.push("stopped");
  return parts.length ? `The last run: ${parts.join("; ")}.` : null;
}

function indexLabel(status: FileIndexStatus): { label: string; percent: number | null } {
  const total = status.total ?? 0;
  const done = status.done ?? 0;
  const percent = total ? Math.round((done / total) * 100) : 0;
  if (status.paused)
    return { label: `Waiting: ${status.paused.toLowerCase()}. Carries on by itself.`, percent };
  if (status.phase === "fixing")
    return {
      label: `Recording: ${done.toLocaleString()} of ${total.toLocaleString()}`,
      percent,
    };
  if (status.phase === "reading")
    return {
      label: `Reading files: ${done.toLocaleString()} of ${total.toLocaleString()}`,
      percent,
    };
  return {
    label: `Listing files… ${(status.listed ?? 0).toLocaleString()} found`,
    percent: null,
  };
}

function FilesCard({ data }: { data: FilesOverview | undefined }) {
  const { tasks } = useMediaIndex();
  const index = useFileIndex();
  const status = data?.index;
  const running = Boolean(status?.running);
  const busy = running || (index.isPending && index.variables === "start");
  const unfilled = (data?.libraries ?? []).filter((library) => !data?.filled[library]);
  const checking = Boolean(data && data.libraries.length > 0 && unfilled.length === 0);
  const differs = tasks.some(isFileTask);
  const finishedAt = status?.finished_at ?? data?.last_run?.finished_at;
  const result = status?.finished_at ? status.result : data?.last_run?.result;
  const failed = status?.phase === "failed" && status.finished_at ? status.error : null;

  const act = (action: "start" | "stop") =>
    index.mutate(action, {
      onSuccess: (answer) => {
        if (action === "start" && !answer.started) toast.info("The index is already running.");
      },
      onError: (error) => toast.error(errorText(error, "Could not do that.")),
    });

  const state = !data ? null : data.libraries.length === 0 ? (
    <span className="state warn">
      <IconAlertTriangle className="ico" aria-hidden />
      No folder to read
    </span>
  ) : unfilled.length === data.libraries.length ? (
    <span className="state">Not indexed yet</span>
  ) : unfilled.length > 0 ? (
    <span className="state warn">
      <IconAlertTriangle className="ico" aria-hidden />
      {andList(unfilled.map((library) => LIBRARY_LABEL[library]))} not indexed
    </span>
  ) : differs ? (
    <span className="state warn">
      <IconAlertTriangle className="ico" aria-hidden />
      Differences found
    </span>
  ) : (
    <span className="state ok">
      <IconCheck className="ico" aria-hidden />
      Matches the disks
    </span>
  );

  const label = busy
    ? status?.fix
      ? "Recording…"
      : checking
        ? "Checking…"
        : "Indexing…"
    : checking
      ? "Check files"
      : "Index files";

  return (
    <div className="gcard">
      <div className="top">
        <div>
          <div className="big">{data ? data.summary.files.toLocaleString() : "–"}</div>
          <div className="label">Video files</div>
        </div>
        {state}
      </div>
      <Libs value={(library) => (data?.summary.libraries[library]?.files ?? 0).toLocaleString()} />
      {running && status && <Bar {...indexLabel(status)} />}
      {data && data.libraries.length === 0 && (
        <p className="note">
          No library folder is set, or none can be read. Settings → Syncing shows the folders from
          the environment file.
        </p>
      )}
      {failed && (
        <p className="refused">
          <IconAlertTriangle className="ico" aria-hidden />
          The last run failed: {failed}
        </p>
      )}
      <div className="foot">
        <span>
          {finishedAt
            ? `Last ${checking ? "check" : "run"} ${whenText(finishedAt)}`
            : data
              ? "Not checked yet"
              : ""}
        </span>
        <div className="actions">
          {running && (
            <button
              type="button"
              className="btn quiet"
              onClick={() => act("stop")}
              disabled={index.isPending}
            >
              <IconPlayerStop className="ico" aria-hidden />
              Stop
            </button>
          )}
          <button
            type="button"
            className="btn"
            onClick={() => !busy && act("start")}
            disabled={!data || data.libraries.length === 0}
            aria-busy={busy || undefined}
            aria-disabled={busy || undefined}
          >
            <IconRefresh className={cn("ico", busy && "spin")} aria-hidden />
            {label}
          </button>
        </div>
      </div>
      <How label={checking ? "What does Check files do?" : "What does Index files do?"}>
        <p>{checking ? HOW.check : HOW.index}</p>
        {!running && checkText(result) && <p>{checkText(result)}</p>}
      </How>
    </div>
  );
}

/* ------------------------------------------------------------------ space */

function SpaceCard({ data }: { data: FilesOverview | undefined }) {
  const at = data?.index.finished_at ?? data?.last_run?.finished_at;
  return (
    <div className="gcard">
      <div className="top">
        <div>
          <div className="big">{data ? <Size bytes={data.summary.bytes} /> : "–"}</div>
          <div className="label">Space used</div>
        </div>
      </div>
      <Libs value={(library) => <Size bytes={data?.summary.libraries[library]?.bytes ?? 0} />} />
      <div className="foot">
        <span>Added up from DragonCP's list{at ? ` at the last check, ${whenText(at)}` : ""}.</span>
      </div>
    </div>
  );
}

export function Glance({
  titles,
  files,
}: {
  titles: TitlesOverview | undefined;
  files: FilesOverview | undefined;
}) {
  return (
    <section className="glance-wrap" aria-labelledby="mi-glance-h">
      <h2 className="sec" id="mi-glance-h">
        At a glance
      </h2>
      <div className="glance">
        <TitlesCard data={titles} />
        <FilesCard data={files} />
        <SpaceCard data={files} />
      </div>
    </section>
  );
}
