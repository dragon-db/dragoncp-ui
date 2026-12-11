import { useEffect, useRef, type MouseEvent } from "react";
import {
  IconChevronDown,
  IconFolder,
  IconLayoutGrid,
  IconList,
  IconSearch,
  IconSortDescending,
  IconVideo,
  IconX,
} from "@tabler/icons-react";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { FILE_PAGE, useFilePages } from "@/hooks/useMediaFiles";
import { TITLE_PAGE, useTitlePages } from "@/hooks/useMediaTitles";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import type { FileLibrary, FileListItem, FileState, FilesOverview } from "@/lib/media-file-types";
import {
  EVENT_LABEL,
  LIBRARY_LABEL,
  LIBRARY_ORDER,
  TITLE_FLAG,
  TITLE_SORTS,
  TITLE_STATE_LABEL,
  episodeOf,
  fileName,
  folderOf,
  libraryLabel,
  plural,
  sourceLabel,
  titleName,
  titleStateOf,
  whenText,
} from "@/lib/media-index-format";
import type { TitleListItem, TitleSort, TitleState, TitlesOverview } from "@/lib/media-title-types";
import { cn } from "@/lib/utils";
import { Poster, TmdbLink } from "./bits";
import { useMediaIndex } from "./context";

/**
 * Library: every title (as a list, or as posters) and every file. A row opens
 * its pop-up; a title's TMDB link opens TMDB in a new tab.
 */

export interface TitleFilters {
  q: string;
  library: FileLibrary | "all";
  state: TitleState | "all";
  view: "list" | "grid";
  sort: TitleSort;
}

export interface FileFilters {
  q: string;
  library: FileLibrary | "all";
  state: FileState | "all";
}

/** Asks a list to put the focus on its pressed filter or its count, once its rows are in. */
export interface FocusRequest {
  target: "chip" | "count";
  n: number;
}

function useFocusOnce(request: FocusRequest | null, ready: boolean) {
  const ref = useRef<HTMLDivElement>(null);
  const done = useRef(0);
  useEffect(() => {
    if (!request || !ready || done.current === request.n) return;
    done.current = request.n;
    const target = ref.current?.querySelector<HTMLElement>(
      request.target === "chip" ? ".chips [aria-pressed='true']" : ".count-line"
    );
    target?.focus({ preventScroll: true });
  }, [request, ready]);
  return ref;
}

/** A click anywhere on a row opens it, through the row's own button. */
function openRow(event: MouseEvent<HTMLTableRowElement>) {
  if ((event.target as HTMLElement).closest("button, a, input, select, summary, label")) return;
  const button = event.currentTarget.querySelector<HTMLButtonElement>("button.nm");
  button?.focus({ preventScroll: true });
  button?.click();
}

function Search({
  value,
  onChange,
  label,
  placeholder,
}: {
  value: string;
  onChange: (value: string) => void;
  label: string;
  placeholder: string;
}) {
  return (
    <label className="search">
      <IconSearch className="ico" aria-hidden />
      <span className="sr">{label}</span>
      <input
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        autoComplete="off"
        spellCheck={false}
      />
    </label>
  );
}

function LibrarySeg({
  value,
  onChange,
}: {
  value: FileLibrary | "all";
  onChange: (value: FileLibrary | "all") => void;
}) {
  return (
    <div className="seg" role="group" aria-label="Library">
      {(["all", ...LIBRARY_ORDER] as const).map((library) => (
        <button
          key={library}
          type="button"
          aria-pressed={value === library}
          onClick={() => onChange(library)}
        >
          {library === "all" ? "All" : LIBRARY_LABEL[library]}
        </button>
      ))}
    </div>
  );
}

function Skeleton({ label }: { label: string }) {
  return (
    <div className="skel" aria-busy="true" aria-label={label}>
      {[70, 45, 60].map((width) => (
        <i key={width} style={{ width: `${width}%` }} />
      ))}
    </div>
  );
}

function Empty({
  title,
  hint,
  action,
}: {
  title: string;
  hint: string;
  action?: { label: string; onClick: () => void };
}) {
  return (
    <div className="empty">
      <b>{title}</b>
      {hint}
      {action && (
        <div>
          <button type="button" className="btn" onClick={action.onClick}>
            {action.label}
          </button>
        </div>
      )}
    </div>
  );
}

function More({
  left,
  step,
  loading,
  onClick,
}: {
  left: number;
  step: number;
  loading: boolean;
  onClick: () => void;
}) {
  if (left <= 0) return null;
  return (
    <div className="more">
      <button
        type="button"
        className="btn"
        onClick={() => !loading && onClick()}
        aria-busy={loading || undefined}
      >
        {loading ? "Loading…" : `Show ${Math.min(step, left).toLocaleString()} more`}
      </button>
    </div>
  );
}

/* ------------------------------------------------------------------ titles */

const TITLE_CHIPS: TitleState[] = ["pick", "split", "waiting", "matched", "none"];
const ATTENTION: TitleState[] = ["pick", "split", "waiting"];

function SortHeader({
  value,
  current,
  label,
  className,
  onSort,
}: {
  value: TitleSort;
  current: TitleSort;
  label: string;
  className?: string;
  onSort: (value: TitleSort) => void;
}) {
  const on = value === current;
  const dir = value === "name" ? "ascending" : "descending";
  return (
    <th scope="col" className={className} aria-sort={on ? dir : undefined}>
      <button type="button" className={cn("sort", on && "on")} onClick={() => onSort(value)}>
        {label}
        <IconChevronDown className={cn("ico dir", on ? dir : "off")} aria-hidden />
      </button>
    </th>
  );
}

/** The TMDB column for a title without a link; the tag by the name says the rest. */
function tmdbState(title: TitleListItem): string {
  const state = titleStateOf(title);
  if (state === "matched") return "Matched";
  if (state === "pick") return "Pick one";
  return state === "none" ? "Not on TMDB" : "No match";
}

function TitleTable({
  rows,
  sort,
  onSort,
  onOpen,
}: {
  rows: TitleListItem[];
  sort: TitleSort;
  onSort: (value: TitleSort) => void;
  onOpen: (title: TitleListItem, opener: HTMLElement) => void;
}) {
  return (
    <table className="tbl titles">
      <thead>
        <tr>
          <th scope="col" className="c-poster">
            <span className="sr">Poster</span>
          </th>
          <SortHeader value="name" current={sort} label="Name" className="c-name" onSort={onSort} />
          <th scope="col" className="c-lib">
            Library
          </th>
          <th scope="col" className="c-src">
            Known by
          </th>
          <SortHeader
            value="files"
            current={sort}
            label="Files"
            className="num c-files"
            onSort={onSort}
          />
          <SortHeader
            value="size"
            current={sort}
            label="Size"
            className="num c-size"
            onSort={onSort}
          />
          <th scope="col" className="c-tmdb">
            TMDB
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.map((title) => {
          const name = titleName(title);
          const flag = TITLE_FLAG[titleStateOf(title)];
          return (
            <tr key={title.id} onClick={openRow}>
              <td className="c-poster">
                <Poster
                  path={title.tmdb?.poster}
                  library={title.media_type}
                  width="w92"
                  className="thumb"
                />
              </td>
              <td className="c-name">
                <button
                  type="button"
                  className="nm"
                  onClick={(event) => onOpen(title, event.currentTarget)}
                >
                  {name}
                </button>
                {flag && <span className="tag warn"> {flag}</span>}
                {title.folder && title.folder !== name && (
                  <span className="sub mono">{title.folder}</span>
                )}
                <span className="mob">
                  <span>{libraryLabel(title.media_type)}</span>
                  <span>
                    {title.files.count ? plural(title.files.count, "file") : "No files recorded"}
                  </span>
                  {title.files.count > 0 && <span>{formatBytes(title.files.bytes)}</span>}
                </span>
              </td>
              <td className="c-lib">{libraryLabel(title.media_type)}</td>
              <td className="c-src">{sourceLabel(title.source)}</td>
              <td className="num c-files">{title.files.count.toLocaleString()}</td>
              <td className="num c-size">{formatBytes(title.files.bytes)}</td>
              <td className="c-tmdb">
                {title.tmdb ? (
                  <TmdbLink kind={title.tmdb.kind} id={title.tmdb.id} name={name} />
                ) : (
                  <span className="none">{tmdbState(title)}</span>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function TitleGrid({
  rows,
  onOpen,
}: {
  rows: TitleListItem[];
  onOpen: (title: TitleListItem, opener: HTMLElement) => void;
}) {
  return (
    <div className="grid">
      {rows.map((title) => {
        const name = titleName(title);
        const flag = TITLE_FLAG[titleStateOf(title)];
        const year = title.tmdb?.year ?? title.year;
        return (
          <div className="tcard" key={title.id}>
            <button
              type="button"
              className="tbtn"
              onClick={(event) => onOpen(title, event.currentTarget)}
            >
              <Poster path={title.tmdb?.poster} library={title.media_type}>
                {flag && <span className="flag">{flag}</span>}
              </Poster>
              <span className="nm">{name}</span>
              <span className="meta">
                {year && <span>{year}</span>}
                <span>{plural(title.files.count, "file")}</span>
                {title.files.count > 0 && <span>{formatBytes(title.files.bytes)}</span>}
              </span>
            </button>
            {title.tmdb && (
              <TmdbLink
                kind={title.tmdb.kind}
                id={title.tmdb.id}
                name={name}
                className="tmdb chip-link"
              />
            )}
          </div>
        );
      })}
    </div>
  );
}

function TitleList({
  filters,
  setFilters,
  overview,
  files,
  focus,
}: {
  filters: TitleFilters;
  setFilters: (next: Partial<TitleFilters>) => void;
  overview: TitlesOverview | undefined;
  files: FilesOverview | undefined;
  focus: FocusRequest | null;
}) {
  const { openPop } = useMediaIndex();
  const q = useDebouncedValue(filters.q.trim(), 300);
  const list = useTitlePages(
    {
      q: q || undefined,
      library: filters.library === "all" ? undefined : filters.library,
      state: filters.state === "all" ? undefined : filters.state,
      sort: filters.sort,
    },
    overview?.scan,
    files?.index.finished_at ?? files?.last_run?.finished_at ?? null
  );
  const pages = list.data?.pages ?? [];
  const first = pages[0];
  const rows = pages.flatMap((page) => page.titles);
  const counts = first?.counts;
  const total = first?.total ?? 0;
  const ref = useFocusOnce(focus, Boolean(first));
  const attention = ATTENTION.some((state) => (counts?.[state] ?? 0) > 0);
  const filtered = Boolean(q) || filters.library !== "all";
  const by = TITLE_SORTS.find((sort) => sort.value === filters.sort)?.by ?? "by name";
  const onOpen = (title: TitleListItem, opener: HTMLElement) =>
    openPop({ type: "title", title }, opener);
  const showAll = () => setFilters({ q: "", library: "all", state: "all" });

  return (
    <div ref={ref}>
      <div className="toolbar">
        <Search
          value={filters.q}
          onChange={(value) => setFilters({ q: value })}
          label="Search titles"
          placeholder="Search a show, film, folder or TMDB id"
        />
        <LibrarySeg value={filters.library} onChange={(library) => setFilters({ library })} />
        <span className="grow" />
        <label className={cn("sortsel", filters.view === "list" && "phone-only")}>
          <IconSortDescending className="ico" aria-hidden />
          <span className="sr">Sort titles</span>
          <select
            value={filters.sort}
            onChange={(event) => setFilters({ sort: event.target.value as TitleSort })}
          >
            {TITLE_SORTS.map((sort) => (
              <option key={sort.value} value={sort.value}>
                {sort.label}
              </option>
            ))}
          </select>
        </label>
        <div className="seg view" role="group" aria-label="View">
          <button
            type="button"
            aria-pressed={filters.view === "list"}
            onClick={() => setFilters({ view: "list" })}
          >
            <IconList className="ico" aria-hidden />
            List
          </button>
          <button
            type="button"
            aria-pressed={filters.view === "grid"}
            onClick={() => setFilters({ view: "grid" })}
          >
            <IconLayoutGrid className="ico" aria-hidden />
            Posters
          </button>
        </div>
      </div>

      {(attention || filters.state !== "all") && counts && (
        <div className="chips" role="group" aria-label="Show">
          {TITLE_CHIPS.filter((state) => counts[state] > 0 || filters.state === state).map(
            (state) => (
              <button
                key={state}
                type="button"
                className={cn("chip", ATTENTION.includes(state) && "warn")}
                aria-pressed={filters.state === state}
                onClick={() => setFilters({ state })}
              >
                {TITLE_STATE_LABEL[state]}{" "}
                <span className="c">{counts[state].toLocaleString()}</span>
              </button>
            )
          )}
          <button
            type="button"
            className="chip"
            aria-pressed={filters.state === "all"}
            onClick={() => setFilters({ state: "all" })}
          >
            All <span className="c">{counts.all.toLocaleString()}</span>
          </button>
        </div>
      )}

      {list.isError ? (
        <p className="refused">
          {errorText(list.error, "Could not load the titles: the backend did not answer.")}
        </p>
      ) : !first ? (
        <Skeleton label="Loading titles" />
      ) : counts?.all === 0 && !filtered ? (
        <Empty
          title="No titles yet"
          hint="Press Scan folders, above, to list every show and film folder on the media server."
        />
      ) : rows.length === 0 ? (
        <Empty
          title={q ? `No title matches “${q}”` : "No title in that state"}
          hint={
            q
              ? "Try part of the folder name, or clear the search."
              : "Nothing in this library is in that state right now."
          }
          action={{ label: "Show all titles", onClick: showAll }}
        />
      ) : (
        <>
          <p className="count-line" tabIndex={-1}>
            {total === counts?.all
              ? plural(total, "title")
              : `${total.toLocaleString()} of ${plural(counts?.all ?? 0, "title")}`}
            , {by}
          </p>
          <div className={cn(list.isPlaceholderData && "loading")}>
            {filters.view === "grid" ? (
              <TitleGrid rows={rows} onOpen={onOpen} />
            ) : (
              <TitleTable
                rows={rows}
                sort={filters.sort}
                onSort={(sort) => setFilters({ sort })}
                onOpen={onOpen}
              />
            )}
          </div>
          <More
            left={total - rows.length}
            step={TITLE_PAGE}
            loading={list.isFetchingNextPage}
            onClick={() => list.fetchNextPage()}
          />
        </>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ files */

const FILE_STATE_LABEL: Record<FileState, string> = {
  here: "Here",
  changed: "DragonCP changed",
  edited: "Edited",
  removed: "Removed",
  tba: "Named TBA",
};

/** What a filter chip says on hover, where its name is not enough. */
const FILE_STATE_HINT: Partial<Record<FileState, string>> = {
  tba:
    "Episodes still named TBA, by these records. Browse media's TBA tags count the same list. " +
    "A file renamed outside DragonCP stays here until Check files records the move.",
};

function FileStateTag({ state }: { state: FileListItem["state"] }) {
  if (state === "edited") return <span className="tag brand"> Tracks edited</span>;
  if (state === "removed") return <span className="tag bad"> Removed</span>;
  return null;
}

function FileTable({
  rows,
  onOpen,
}: {
  rows: FileListItem[];
  onOpen: (file: FileListItem, opener: HTMLElement) => void;
}) {
  return (
    <table className="tbl files">
      <thead>
        <tr>
          <th scope="col" className="c-poster">
            <span className="sr">Poster</span>
          </th>
          <th scope="col" className="c-name">
            Name
          </th>
          <th scope="col" className="c-lib">
            Library
          </th>
          <th scope="col" className="c-when">
            Last change
          </th>
          <th scope="col" className="num c-size">
            Size
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.map((file) => {
          const name = fileName(file.rel_path);
          const episode = episodeOf(name);
          return (
            <tr key={file.id} onClick={openRow}>
              <td className="c-poster">
                <Poster
                  path={file.title_poster}
                  library={file.media_type}
                  width="w92"
                  className="thumb"
                />
              </td>
              <td className="c-name">
                <button
                  type="button"
                  className="nm"
                  onClick={(event) => onOpen(file, event.currentTarget)}
                >
                  {episode && <span className="tag ep">{episode}</span>} {name}
                </button>
                <FileStateTag state={file.state} />
                <span className="sub">{folderOf(file.rel_path).split("/").join(" / ")}</span>
                <span className="mob">
                  <span>{libraryLabel(file.media_type)}</span>
                  <span>{formatBytes(file.size)}</span>
                </span>
              </td>
              <td className="c-lib">{libraryLabel(file.media_type)}</td>
              <td className="c-when">
                {file.last_kind ? EVENT_LABEL[file.last_kind] : "Found here"}
                {file.last_at ? `, ${whenText(file.last_at)}` : ""}
              </td>
              <td className="num c-size">{formatBytes(file.size)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function FileList({
  filters,
  setFilters,
  titleId,
  onClearTitle,
  overview,
  focus,
}: {
  filters: FileFilters;
  setFilters: (next: Partial<FileFilters>) => void;
  titleId?: number;
  onClearTitle: () => void;
  overview: FilesOverview | undefined;
  focus: FocusRequest | null;
}) {
  const { openPop } = useMediaIndex();
  const q = useDebouncedValue(filters.q.trim(), 300);
  const list = useFilePages(
    {
      q: q || undefined,
      library: filters.library === "all" ? undefined : filters.library,
      state: filters.state === "all" ? undefined : filters.state,
      title: titleId,
    },
    overview
  );
  const pages = list.data?.pages ?? [];
  const first = pages[0];
  const rows = pages.flatMap((page) => page.files);
  const counts = first?.counts;
  const total = first?.total ?? 0;
  const ref = useFocusOnce(focus, Boolean(first));
  const filtered = Boolean(q) || filters.library !== "all" || titleId !== undefined;
  const titleRow = rows.find((row) => row.title_folder);
  const onOpen = (file: FileListItem, opener: HTMLElement) =>
    openPop({ type: "file", fileId: file.id }, opener);
  const showAll = () => setFilters({ q: "", library: "all", state: "all" });

  const chips: FileState[] = [
    "here",
    "changed",
    ...(["edited", "removed", "tba"] as const).filter(
      (state) => (counts?.[state] ?? 0) > 0 || filters.state === state
    ),
  ];

  return (
    <div ref={ref}>
      <div className="toolbar">
        <Search
          value={filters.q}
          onChange={(value) => setFilters({ q: value })}
          label="Search files"
          placeholder="Search a file or folder name"
        />
        <LibrarySeg value={filters.library} onChange={(library) => setFilters({ library })} />
      </div>
      {titleId !== undefined && (
        <div className="of-title">
          <Poster
            path={titleRow?.title_poster}
            library={titleRow?.media_type}
            width="w92"
            className="thumb"
          />
          <span>
            Files of <b>{titleRow?.title_folder ?? "one title"}</b>
          </span>
          <button type="button" className="btn quiet sm" onClick={onClearTitle}>
            <IconX className="ico" aria-hidden />
            Every title
          </button>
        </div>
      )}
      {counts && (
        <div className="chips" role="group" aria-label="Show">
          {chips.map((state) => (
            <button
              key={state}
              type="button"
              className="chip"
              title={FILE_STATE_HINT[state]}
              aria-pressed={filters.state === state}
              onClick={() => setFilters({ state })}
            >
              {FILE_STATE_LABEL[state]} <span className="c">{counts[state].toLocaleString()}</span>
            </button>
          ))}
          <button
            type="button"
            className="chip"
            aria-pressed={filters.state === "all"}
            onClick={() => setFilters({ state: "all" })}
          >
            All <span className="c">{counts.all.toLocaleString()}</span>
          </button>
        </div>
      )}
      {list.isError ? (
        <p className="refused">
          {errorText(list.error, "Could not load the files: the backend did not answer.")}
        </p>
      ) : !first ? (
        <Skeleton label="Loading files" />
      ) : counts?.all === 0 && !filtered ? (
        <Empty
          title="No files recorded yet"
          hint="Press Index files, above, to read every video file on the media server's own disks into this list."
        />
      ) : rows.length === 0 ? (
        <Empty
          title={
            filters.state === "changed" && !filtered
              ? "DragonCP has changed nothing yet"
              : q
                ? `No file matches “${q}”`
                : "No file in that state"
          }
          hint={
            filters.state === "changed" && !filtered
              ? "Every file still has only its first line, Found here. A sync, Explore, Edit tracks, a rename or a restore adds the next one."
              : q
                ? "Try part of the file or folder name, or clear the search."
                : "No file here is in that state right now."
          }
          action={{ label: "Show all files", onClick: showAll }}
        />
      ) : (
        <>
          <p className="count-line" tabIndex={-1}>
            {rows.length < total
              ? `Showing ${rows.length.toLocaleString()} of ${plural(total, "file")}`
              : plural(total, "file")}
          </p>
          <div className={cn(list.isPlaceholderData && "loading")}>
            <FileTable rows={rows} onOpen={onOpen} />
          </div>
          <More
            left={total - rows.length}
            step={FILE_PAGE}
            loading={list.isFetchingNextPage}
            onClick={() => list.fetchNextPage()}
          />
        </>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ section */

export function Library({
  tab,
  onTab,
  titleId,
  onClearTitle,
  titleFilters,
  setTitleFilters,
  fileFilters,
  setFileFilters,
  titles,
  files,
  focus,
}: {
  tab: "titles" | "files";
  onTab: (tab: "titles" | "files") => void;
  titleId?: number;
  onClearTitle: () => void;
  titleFilters: TitleFilters;
  setTitleFilters: (next: Partial<TitleFilters>) => void;
  fileFilters: FileFilters;
  setFileFilters: (next: Partial<FileFilters>) => void;
  titles: TitlesOverview | undefined;
  files: FilesOverview | undefined;
  focus: FocusRequest | null;
}) {
  const tabs = [
    { value: "titles" as const, label: "Titles", icon: IconFolder, count: titles?.summary.total },
    {
      value: "files" as const,
      label: "Files",
      icon: IconVideo,
      count: files?.summary.files,
    },
  ];
  return (
    <section className="lib-sec" id="mi-lib" aria-labelledby="mi-lib-h">
      <div className="lib-head">
        <h2 className="sec" id="mi-lib-h" tabIndex={-1}>
          Library
        </h2>
        <div className="tabs" role="tablist" aria-label="Library">
          {tabs.map((item) => (
            <button
              key={item.value}
              type="button"
              role="tab"
              aria-selected={tab === item.value}
              onClick={() => onTab(item.value)}
            >
              <item.icon className="ico" aria-hidden />
              {item.label}
              {item.count !== undefined && <span className="c">{item.count.toLocaleString()}</span>}
            </button>
          ))}
        </div>
      </div>
      {tab === "titles" ? (
        <TitleList
          filters={titleFilters}
          setFilters={setTitleFilters}
          overview={titles}
          files={files}
          focus={focus}
        />
      ) : (
        <FileList
          key={titleId ?? "every"}
          filters={fileFilters}
          setFilters={setFileFilters}
          titleId={titleId}
          onClearTitle={onClearTitle}
          overview={files}
          focus={focus}
        />
      )}
    </section>
  );
}
