import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import { IconAlertTriangle, IconFlask } from "@tabler/icons-react";
import { MediaIndexContext, type MediaIndexApi, type Pop } from "@/components/media-index/context";
import { Glance } from "@/components/media-index/glance";
import {
  Library,
  type FileFilters,
  type FocusRequest,
  type TitleFilters,
} from "@/components/media-index/library";
import { NeedsYou } from "@/components/media-index/needs-you";
import { MediaIndexPop } from "@/components/media-index/pop";
import "@/components/media-index/media-index.css";
import { useFilesOverview } from "@/hooks/useMediaFiles";
import { useTitleList, useTitlesOverview } from "@/hooks/useMediaTitles";
import { buildTasks } from "@/lib/media-index-tasks";
import type { TitleSort, TitleState } from "@/lib/media-title-types";

/**
 * Media index: what is on the media server, and what DragonCP has recorded
 * about each show, film and file (2.3.6 layout, approved 2026-12-06).
 *
 * Three parts, top to bottom: Needs you (one card per thing to look at; each
 * opens a pop-up with the side-by-side rows and its one action), At a glance
 * (titles, files, space, each with its refresh button), and Library (every
 * title as a list or posters, every file). No side panels: every detail opens
 * in the one pop-up, which rises from the bottom on a phone.
 */

export const MEDIA_INDEX_TABS = ["titles", "files"] as const;
export type MediaIndexTab = (typeof MEDIA_INDEX_TABS)[number];

const PREF = "dragoncp.media-index.";

/** A per-browser convenience (list or posters, the sort); never needed to work. */
function readPref<T extends string>(key: string, allowed: readonly T[], fallback: T): T {
  try {
    const value = window.localStorage.getItem(PREF + key);
    return value && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
  } catch {
    return fallback;
  }
}

function writePref(key: string, value: string) {
  try {
    window.localStorage.setItem(PREF + key, value);
  } catch {
    // Private window or blocked storage: the choice just isn't remembered.
  }
}

const VIEWS = ["list", "grid"] as const;
const SORTS: readonly TitleSort[] = ["name", "size", "files", "year"];

function scrollToLibrary() {
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  requestAnimationFrame(() =>
    document
      .getElementById("mi-lib")
      ?.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" })
  );
}

export function MediaIndexPage({
  tab,
  titleId,
  query,
}: {
  tab: MediaIndexTab;
  /** Files: only this title's files. */
  titleId?: number;
  /** Files: start with this search. */
  query?: string;
}) {
  const navigate = useNavigate();
  const titles = useTitlesOverview();
  const files = useFilesOverview();
  const needsPick = (titles.data?.summary.tmdb.needs_pick ?? 0) > 0;
  const pickList = useTitleList(
    { state: "pick", limit: 200, offset: 0 },
    titles.data?.scan,
    null,
    needsPick
  );
  const pickData = pickList.data?.titles;
  const pickTitles = useMemo(() => (needsPick ? (pickData ?? []) : []), [needsPick, pickData]);
  const tasks = useMemo(() => buildTasks(files.data, titles.data), [files.data, titles.data]);

  /* ---- the pop-up ---- */
  const [pop, setPop] = useState<Pop | null>(null);
  const [popN, setPopN] = useState(0);
  const isOpen = useRef(false);
  const opener = useRef<HTMLElement | null>(null);
  const pageTakesFocus = useRef(false);
  const escape = useRef<(() => boolean) | null>(null);

  const openPop = useCallback((next: Pop, from?: HTMLElement | null) => {
    if (!isOpen.current) {
      opener.current = from ?? null;
      pageTakesFocus.current = false;
      isOpen.current = true;
    }
    escape.current = null;
    setPop(next);
    setPopN((n) => n + 1);
  }, []);

  const closePop = useCallback(() => {
    isOpen.current = false;
    escape.current = null;
    setPop(null);
  }, []);

  const setEscape = useCallback((handler: (() => boolean) | null) => {
    escape.current = handler;
  }, []);

  const finalFocus = useCallback((): HTMLElement | boolean => {
    if (pageTakesFocus.current) return false;
    const element = opener.current;
    if (element?.isConnected) return element;
    return (
      document.getElementById("mi-needs-h") ??
      document.getElementById("mi-clear") ??
      document.getElementById("mi-lib-h") ??
      true
    );
  }, []);

  /* ---- the library's filters ---- */
  const [titleFilters, setTitleFilterState] = useState<TitleFilters>(() => ({
    q: "",
    library: "all",
    state: "all",
    view: readPref("view", VIEWS, "list"),
    sort: readPref("sort", SORTS, "name"),
  }));
  const setTitleFilters = useCallback(
    (next: Partial<TitleFilters>) => setTitleFilterState((current) => ({ ...current, ...next })),
    []
  );
  useEffect(() => writePref("view", titleFilters.view), [titleFilters.view]);
  useEffect(() => writePref("sort", titleFilters.sort), [titleFilters.sort]);

  const [fileFilters, setFileFilterState] = useState<FileFilters>(() => ({
    q: query ?? "",
    library: "all",
    state: "here",
  }));
  const setFileFilters = useCallback(
    (next: Partial<FileFilters>) => setFileFilterState((current) => ({ ...current, ...next })),
    []
  );
  // Another page links here with a file's name: start the file list on it.
  const [linkedQuery, setLinkedQuery] = useState(query);
  if (query !== linkedQuery) {
    setLinkedQuery(query);
    if (query !== undefined) setFileFilterState((current) => ({ ...current, q: query }));
  }

  const [focus, setFocus] = useState<FocusRequest | null>(null);

  const showTitles = useCallback(
    (state: TitleState) => {
      pageTakesFocus.current = true;
      closePop();
      setTitleFilters({ state, q: "", library: "all" });
      navigate({ to: "/media-index", search: { tab: "titles" }, replace: true });
      setFocus((current) => ({ target: "chip", n: (current?.n ?? 0) + 1 }));
      scrollToLibrary();
    },
    [closePop, navigate, setTitleFilters]
  );

  const openFiles = useCallback(
    (id: number) => {
      pageTakesFocus.current = true;
      closePop();
      setFileFilters({ q: "", library: "all", state: "all" });
      navigate({ to: "/media-index", search: { tab: "files", title: id } });
      setFocus((current) => ({ target: "count", n: (current?.n ?? 0) + 1 }));
      scrollToLibrary();
    },
    [closePop, navigate, setFileFilters]
  );

  const api = useMemo<MediaIndexApi>(
    () => ({
      openPop,
      closePop,
      showTitles,
      openFiles,
      setEscape,
      tasks,
      titles: titles.data,
      files: files.data,
      pickTitles,
    }),
    [
      openPop,
      closePop,
      showTitles,
      openFiles,
      setEscape,
      tasks,
      titles.data,
      files.data,
      pickTitles,
    ]
  );

  const ready = Boolean(titles.data && files.data);
  const indexed = Object.keys(files.data?.filled ?? {}).length > 0;

  return (
    <MediaIndexContext.Provider value={api}>
      <div className="mi">
        <header className="page-head">
          <h1>Media index</h1>
          <p>
            What is on the media server, and what DragonCP has recorded about each show, film and
            file.
          </p>
          {files.data?.test_mode && (
            <p className="test-line">
              <IconFlask className="ico" aria-hidden />
              Test mode: syncs only rehearse. Scans, checks and Record work normally.
            </p>
          )}
          {(titles.isError || files.isError) && (
            <p className="error-line">
              <IconAlertTriangle className="ico" aria-hidden />
              Could not load the media index: the backend did not answer, or is older than this
              page. Restart the backend.
            </p>
          )}
        </header>

        <NeedsYou ready={ready} indexed={indexed} />
        <Glance titles={titles.data} files={files.data} />
        <Library
          tab={tab}
          onTab={(next) => navigate({ to: "/media-index", search: { tab: next }, replace: true })}
          titleId={titleId}
          onClearTitle={() =>
            navigate({ to: "/media-index", search: { tab: "files" }, replace: true })
          }
          titleFilters={titleFilters}
          setTitleFilters={setTitleFilters}
          fileFilters={fileFilters}
          setFileFilters={setFileFilters}
          titles={titles.data}
          files={files.data}
          focus={focus}
        />
        <MediaIndexPop
          pop={pop}
          popN={popN}
          onClose={closePop}
          escape={escape}
          finalFocus={finalFocus}
        />
      </div>
    </MediaIndexContext.Provider>
  );
}
