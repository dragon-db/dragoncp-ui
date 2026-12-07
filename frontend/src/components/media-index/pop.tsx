import { useEffect, useRef, useState, type RefObject } from "react";
import { Dialog } from "@base-ui/react/dialog";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconCheck,
  IconExternalLink,
  IconSearch,
  IconVideo,
  IconX,
} from "@tabler/icons-react";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useFileDetail } from "@/hooks/useMediaFiles";
import { useTitleTmdb, useTmdbCandidates } from "@/hooks/useMediaTitles";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import type { FileEvent, FileRow } from "@/lib/media-file-types";
import {
  EVENT_LABEL,
  fileName,
  folderOf,
  libraryLabel,
  matchedByText,
  plural,
  sourceLabel,
  titleName,
  titleStateOf,
  tmdbUrl,
  whenText,
} from "@/lib/media-index-format";
import type { MediaTitle, TitleListItem } from "@/lib/media-title-types";
import { cn } from "@/lib/utils";
import { Poster, TmdbLink } from "./bits";
import { useMediaIndex, type Pop } from "./context";
import { TaskPop } from "./task-pop";

/**
 * The page's one pop-up: centred on a computer, rising from the bottom on a
 * phone. Opening another while it is open swaps it in place.
 */

/* ------------------------------------------------------------------ a title */

const TMDB_STATE: Record<string, string> = {
  pick: "Needs a pick: TMDB found more than one possible match",
  waiting: "Not looked up yet. The next scan asks TMDB.",
  none: "Not on TMDB, as an admin said",
  split: "None: another folder here has this show's match",
};

function TitlePop({ title }: { title: TitleListItem }) {
  const { openFiles, openPop, titles, tasks } = useMediaIndex();
  const name = titleName(title);
  const state = titleStateOf(title);
  const year = title.tmdb?.year ?? title.year;
  const url = title.tmdb ? tmdbUrl(title.tmdb.kind, title.tmdb.id) : null;
  const canPick = Boolean(titles?.tmdb_key && title.folder);
  const pickFirst = canPick && state === "pick";
  // Files in this folder that a check found moved here and nobody has recorded yet.
  const moved = tasks.reduce(
    (sum, task) =>
      task.kind === "moved" && task.library === title.media_type && title.folder
        ? sum +
          task.check.examples.moved.filter((move) => move.to.startsWith(`${title.folder}/`)).length
        : sum,
    0
  );
  return (
    <div className="pop-body">
      <div className="tpop">
        <Poster
          path={title.tmdb?.poster}
          library={title.media_type}
          width="w500"
          className="hero-poster"
        />
        <div className="tinfo">
          <div>
            <Dialog.Title>{name}</Dialog.Title>
            <p className="sub">
              {year && <span>{year}</span>}
              <span>{libraryLabel(title.media_type)}</span>
            </p>
          </div>
          {title.split_with && title.split_with.length > 0 && (
            <p className="refused">
              <IconAlertTriangle className="ico" aria-hidden />
              <span>
                Same show as the folder{" "}
                {title.split_with.map((other) => `“${other.folder}”`).join(" and ")}. Move the files
                into one folder, then press Scan folders.
              </span>
            </p>
          )}
          {moved > 0 && (
            <p className="refused">
              <IconAlertTriangle className="ico" aria-hidden />
              <span>
                {plural(moved, "file")} in this folder moved here outside DragonCP and{" "}
                {moved === 1 ? "is" : "are"} not recorded yet.
              </span>
            </p>
          )}
          <dl className="facts">
            <dt>Folder</dt>
            <dd className="mono">{title.folder ?? "None"}</dd>
            <dt>Known by</dt>
            <dd>{sourceLabel(title.source)}</dd>
            <dt>TMDB</dt>
            <dd>
              {title.tmdb
                ? `${title.tmdb.id}, ${matchedByText(title.tmdb)}`
                : (TMDB_STATE[state] ?? "None")}
            </dd>
            <dt>Files</dt>
            <dd>{title.files.count ? plural(title.files.count, "file") : "None recorded yet"}</dd>
            <dt>Size</dt>
            <dd>{formatBytes(title.files.bytes)}</dd>
          </dl>
          <div className="actions">
            {title.files.count > 0 && (
              <button
                type="button"
                className={cn("btn", !pickFirst && "primary")}
                onClick={() => openFiles(title.id)}
              >
                <IconVideo className="ico" aria-hidden />
                Open its files
              </button>
            )}
            {url && (
              <a className="btn" href={url} target="_blank" rel="noopener noreferrer">
                <IconExternalLink className="ico" aria-hidden />
                Open on TMDB
              </a>
            )}
            {canPick && (
              <button
                type="button"
                className={cn("btn", pickFirst ? "primary" : "quiet")}
                onClick={() => openPop({ type: "tmdb", title, back: { type: "title", title } })}
              >
                <IconSearch className="ico" aria-hidden />
                {title.tmdb ? "Change match" : "Pick on TMDB"}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ a file */

function stateTag(file: FileRow) {
  if (file.state === "removed")
    return <span className="tag bad">Removed from the media server</span>;
  if (file.state === "edited")
    return <span className="tag brand">On disk, tracks edited with Edit tracks</span>;
  return (
    <span className="tag ok">
      <IconCheck className="ico" aria-hidden />
      On disk
    </span>
  );
}

function EventItem({ event }: { event: FileEvent }) {
  const moved = event.path_before && event.path_after && event.path_before !== event.path_after;
  const resized =
    event.size_before != null && event.size_after != null && event.size_before !== event.size_after;
  return (
    <li>
      <span>
        <b>{EVENT_LABEL[event.kind] ?? event.kind}</b>
        <span className="when">
          {whenText(event.at)}
          {event.actor_name ? `, by ${event.actor_name}` : ""}
        </span>
      </span>
      {event.summary && <p>{event.summary}</p>}
      {moved && <p className="was">was {event.path_before}</p>}
      {resized && (
        <p>
          Size {formatBytes(event.size_before)} to {formatBytes(event.size_after)}
        </p>
      )}
      {(event.transfer_id || event.backup_capture_id || event.edit_job_id) && (
        <span className="links">
          {event.transfer_id && <span className="tag">Transfer {event.transfer_id}</span>}
          {event.backup_capture_id && <span className="tag">Kept in Backups</span>}
          {event.edit_job_id && <span className="tag">Edit {event.edit_job_id}</span>}
        </span>
      )}
    </li>
  );
}

function FilePop({ fileId }: { fileId: number }) {
  const detail = useFileDetail(fileId);
  const data = detail.data;
  if (detail.isError) {
    return (
      <div className="pop-body">
        <Dialog.Title>File history</Dialog.Title>
        <p className="refused">
          <IconAlertTriangle className="ico" aria-hidden />
          {errorText(detail.error, "Could not load this file.")}
        </p>
      </div>
    );
  }
  if (!data) {
    return (
      <div className="pop-body" aria-busy="true">
        <Dialog.Title>Loading the file's history…</Dialog.Title>
      </div>
    );
  }
  const { file, title } = data;
  const name = fileName(file.rel_path);
  const titleLabel = title?.folder ?? title?.title ?? null;
  return (
    <div className="pop-body">
      <div className="fpop-head">
        <Poster
          path={title?.poster}
          library={file.media_type}
          width="w154"
          className="hero-poster"
        />
        <div>
          <Dialog.Title>{name}</Dialog.Title>
          <p className="sub">{folderOf(file.rel_path).split("/").join(" / ")}</p>
        </div>
      </div>
      <dl className="facts">
        <dt>Now</dt>
        <dd>{stateTag(file)}</dd>
        <dt>Size</dt>
        <dd>{formatBytes(file.size)}</dd>
        <dt>Library</dt>
        <dd>{libraryLabel(file.media_type)}</dd>
        {titleLabel && (
          <>
            <dt>Show or film</dt>
            <dd className="with-link">
              <span>{titleLabel}</span>
              <TmdbLink
                kind={title?.tmdb_kind ?? (file.media_type === "movies" ? "movie" : "tv")}
                id={title?.tmdb_id}
                name={titleLabel}
              />
            </dd>
          </>
        )}
        <dt>First recorded</dt>
        <dd>{whenText(file.first_seen_at) || "Not known"}</dd>
        <dt>Last synced</dt>
        <dd>
          {file.last_synced_at
            ? whenText(file.last_synced_at)
            : "Not by a sync since it was recorded"}
        </dd>
        <dt>Last checked</dt>
        <dd>{file.last_checked_at ? whenText(file.last_checked_at) : "Not checked yet"}</dd>
      </dl>
      <div>
        <h3>History, newest first</h3>
        <ol className="timeline">
          {data.events.map((event) => (
            <EventItem key={event.id} event={event} />
          ))}
        </ol>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ the TMDB picker */

function TmdbPop({ title, back }: { title: MediaTitle; back: Pop | null }) {
  const { openPop, closePop } = useMediaIndex();
  const [typed, setTyped] = useState("");
  const query = useDebouncedValue(typed.trim(), 400);
  const candidates = useTmdbCandidates(title.id, query, true);
  const tmdb = useTitleTmdb();
  const results = candidates.data?.results ?? [];
  const film = title.media_type === "movies";
  const state = titleStateOf(title);
  const canForget = Boolean(title.tmdb_none || title.tmdb?.matched_by === "admin");

  const act = (action: "pick" | "none" | "again", tmdbId?: number) =>
    tmdb.mutate(
      { titleId: title.id, action, tmdbId },
      {
        onSuccess: (result) => {
          if (result.took_from) {
            toast.warning(
              `Saved. “${result.took_from.folder}” had the same show and lost its match: both folders now show as In two folders.`
            );
          } else {
            toast.success(
              action === "pick"
                ? "TMDB match saved."
                : action === "none"
                  ? "Marked as not on TMDB."
                  : "Forgotten. The next scan looks it up again."
            );
          }
          if (back?.type === "title") {
            openPop({ type: "title", title: { ...back.title, ...result.title } });
          } else if (back) {
            openPop(back);
          } else {
            closePop();
          }
        },
        onError: (error) => toast.error(errorText(error, "Could not save that.")),
      }
    );

  return (
    <>
      <div className="pop-body">
        <div className="fpop-head">
          <Poster
            path={title.tmdb?.poster}
            library={title.media_type}
            width="w154"
            className="hero-poster"
          />
          <div>
            <Dialog.Title>Which {film ? "film" : "show"} is this?</Dialog.Title>
            <p className="sub">
              <span className="mono">{title.folder}</span>
              <span>{libraryLabel(title.media_type)}</span>
            </p>
            <p className="note">
              {title.tmdb
                ? `Now ${title.tmdb.name ?? "TMDB"}${title.tmdb.year ? ` (${title.tmdb.year})` : ""}, ${matchedByText(title.tmdb)}. A pick here replaces it.`
                : state === "pick"
                  ? "TMDB had no single result with the same name and year, so pick it here."
                  : state === "none"
                    ? "Marked as not on TMDB. Pick one here if it is there after all."
                    : "Pick its TMDB entry here, or leave it for the next scan."}
            </p>
          </div>
        </div>
        <label className="pick-search">
          <IconSearch className="ico" aria-hidden />
          <span className="sr">{film ? "Film name" : "Show name"}</span>
          <input
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            placeholder={
              candidates.data?.query
                ? `Searching for “${candidates.data.query}”`
                : film
                  ? "Film name"
                  : "Show name"
            }
            autoComplete="off"
            spellCheck={false}
          />
        </label>
        {candidates.isLoading ? (
          <p className="note">Searching TMDB…</p>
        ) : candidates.isError ? (
          <p className="refused">
            <IconAlertTriangle className="ico" aria-hidden />
            {errorText(candidates.error, "TMDB could not be searched.")}
          </p>
        ) : results.length === 0 ? (
          <p className="note">Nothing on TMDB by that name. Try a shorter or the original name.</p>
        ) : (
          <ul className="cands">
            {results.map((row) => {
              const current = title.tmdb?.id === row.tmdb_id;
              return (
                <li className="cand" key={row.tmdb_id}>
                  <Poster
                    path={row.poster_path}
                    library={title.media_type}
                    width="w154"
                    className="tp"
                  />
                  <div>
                    <span className="nm">{row.name}</span>
                    {row.year && <span className="yr">{row.year}</span>}
                    {row.original_name && row.original_name !== row.name && (
                      <p>{row.original_name}</p>
                    )}
                    {row.overview && <p className="ov">{row.overview}</p>}
                    {row.held_by && (
                      <p className="held">
                        Already the match for “{row.held_by.folder}”. Picking it here takes it away.
                        If both folders are this show, move the files into one folder instead.
                      </p>
                    )}
                  </div>
                  <button
                    type="button"
                    className="btn sm"
                    disabled={tmdb.isPending || current}
                    onClick={() => act("pick", row.tmdb_id)}
                  >
                    {current ? "Current" : "This one"}
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
      <div className="pop-foot">
        <div className="actions">
          <span className="note">
            {canForget
              ? "Or forget this answer and let the next scan look again."
              : "Home video, or not on TMDB at all?"}
          </span>
          {canForget && (
            <button
              type="button"
              className="btn quiet"
              disabled={tmdb.isPending}
              onClick={() => act("again")}
            >
              Search again
            </button>
          )}
          {!title.tmdb_none && (
            <button
              type="button"
              className="btn quiet"
              disabled={tmdb.isPending}
              onClick={() => act("none")}
            >
              Not on TMDB
            </button>
          )}
          {back && (
            <button type="button" className="btn" onClick={() => openPop(back)}>
              Back
            </button>
          )}
        </div>
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ the shell */

function Content({ pop }: { pop: Pop }) {
  switch (pop.type) {
    case "task":
      return <TaskPop taskKey={pop.key} />;
    case "title":
      return <TitlePop title={pop.title} />;
    case "file":
      return <FilePop fileId={pop.fileId} />;
    case "tmdb":
      return <TmdbPop title={pop.title} back={pop.back} />;
  }
}

export function MediaIndexPop({
  pop,
  popN,
  onClose,
  escape,
  finalFocus,
}: {
  pop: Pop | null;
  /** Changes with every pop-up opened, so a swap starts fresh. */
  popN: number;
  onClose: () => void;
  escape: RefObject<(() => boolean) | null>;
  finalFocus: () => HTMLElement | boolean;
}) {
  // While it plays out, the pop-up keeps showing what it showed.
  const [shown, setShown] = useState(pop);
  if (pop && pop !== shown) setShown(pop);
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (popN > 0) closeRef.current?.focus({ preventScroll: true });
  }, [popN]);

  return (
    <Dialog.Root
      open={pop !== null}
      onOpenChange={(open, details) => {
        if (open) return;
        // Escape cancels an open question first, then closes.
        if (details.reason === "escape-key" && escape.current?.()) return;
        onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Backdrop className="mi-backdrop" />
        <Dialog.Popup
          className={cn("mi-pop", shown?.type)}
          initialFocus={closeRef}
          finalFocus={finalFocus}
        >
          <div className="pop-in" key={popN}>
            <div className="pop-top">
              <Dialog.Close ref={closeRef} className="btn quiet x" aria-label="Close">
                <IconX className="ico" aria-hidden />
              </Dialog.Close>
            </div>
            {shown && <Content pop={shown} />}
          </div>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
