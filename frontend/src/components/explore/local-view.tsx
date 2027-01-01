import { Action, Facts, type ActionProps } from "./inspector-bits";
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { toast } from "sonner";
import { useReplacedEdits } from "@/hooks/useMediaFiles";
import {
  IconAdjustmentsHorizontal,
  IconArrowLeft,
  IconArchive,
  IconArrowMerge,
  IconChevronRight,
  IconClipboard,
  IconCopy,
  IconDeselect,
  IconDots,
  IconDotsVertical,
  IconFile,
  IconMovie,
  IconFlask,
  IconFolder,
  IconFolderPlus,
  IconHistory,
  IconUpload,
  IconInfoCircle,
  IconLink,
  IconLoader2,
  IconPencil,
  IconPhoto,
  IconScissors,
  IconSearch,
  IconSelectAll,
  IconTag,
  IconTool,
  IconTrash,
  IconX,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ScrollArea } from "@/components/ui/scroll-area";

import { Skeleton } from "@/components/ui/skeleton";
import { FilesPop, type FilesPopState } from "@/components/local-files/files-pop";
import { PicturePop } from "@/components/local-files/picture-pop";
import { UploadPop, type UploadTarget } from "@/components/local-files/upload-pop";
import { sizeText } from "@/components/local-files/vocab";
import "@/components/remote-space/remote-space.css";
import "@/components/local-files/local-files.css";
import { BackUpPop } from "@/components/backups/back-up-pop";
import { KeptMarker, KeptVersionsPop } from "@/components/backups/kept-versions";
import { useBackupRunEvents, useBackupsForMedia, type BackUpScope } from "@/hooks/useBackups";
import { useLocalFacts, useLocalFiles } from "@/hooks/useLocalFiles";
import { useMediaQuery } from "@/hooks/use-media-query";
import { hasTitles } from "@/hooks/useRenames";
import { errorText } from "@/lib/api-error";
import type {
  FileEntry,
  FileFacts,
  FileJob,
  FileLibrary,
  FileLibraryInfo,
  FileRequest,
} from "@/lib/local-files-types";
import type { ExploreSeason } from "@/lib/explore-types";
import { keptKeyForFile, type KeptScope } from "@/lib/kept-versions";
import { namedFor, titleCounts } from "@/lib/rename-types";
import { ago, dateTime, toMs } from "@/lib/time";
import { cn } from "@/lib/utils";
import { useSocket } from "@/hooks/useSocket";
import { useFileClipboard, type Clip } from "@/stores/file-clipboard";
import { Row, TableShell, Td, Th, TickCell, ViewModes, type ViewMode } from "./contents-table";
import { revealRow } from "./reveal-row";
import {
  MenuItems,
  MenuScrollArea,
  MenuTarget,
  RowMenus,
  type MenuEntry,
  type MenuSpec,
} from "./row-menu";
import { CopyLocations, LocationIcon, NestedTag, TitlesTag } from "./explore-bits";
import { NestedBanner, TitlesBanner, TitlesLibraryStrip } from "./tool-banners";
import { trackScopeOf, useLocalTools } from "./use-local-tools";
import { useTitleRenames } from "./use-title-renames";
import {
  ExpandAll,
  ActionsDialog,
  ExploreToolbar,
  type ExploreFilter,
  LIBRARIES,
} from "./view-switch";

/**
 * Explore's Local view: one library as it is on the media server's own disks.
 *
 * The same three panes as the Remote view — titles on the left, the open
 * folder in the middle, what can be done on the right — but nothing here asks
 * the remote server anything, so it works with that connection down.
 *
 * Cut and Copy only take a note of what was picked. Nothing on the disk
 * changes until a paste, rename or delete has been read in the review pop-up,
 * and the server works the plan out again before it runs it.
 *
 * Everything that changes a file on the media server is here and only here
 * (operator, 2026-12-17): Repair for files in a nested folder, Edit tracks,
 * and What's inside for one file. Episode titles for files still named TBA
 * are here for every title; the Remote view keeps them for the ones it lists.
 */

const SELECT_COL = "w-8 overflow-visible pl-2 sm:w-9 sm:pl-3";
const NAME_COL = "pl-0 sm:pl-3";
/** A file name is what this view is for: it wraps rather than being cut short. */
const NAME_CELL = "h-auto min-h-[38px] overflow-visible py-2 whitespace-normal";
const MENU_COL = "w-9 overflow-visible pr-1 pl-0 sm:w-10 sm:pr-2";
const SCROLL_X =
  "overflow-x-auto overscroll-x-contain whitespace-nowrap [scrollbar-width:none] [&::-webkit-scrollbar]:hidden";
/** Rows drawn at once. A library of thousands of loose files still opens fast. */
const PAGE = 300;
const NO_PATHS: ReadonlySet<string> = new Set();

const LINK_LOCK = "This is a link. DragonCP leaves links alone.";
const BUSY_LOCK = "A sync is using this title. It can be changed when the sync has finished.";

function parentOf(path: string): string {
  const cut = path.lastIndexOf("/");
  return cut < 0 ? "" : path.slice(0, cut);
}

function count(number: number, word: string): string {
  return `${number} ${word}${number === 1 ? "" : "s"}`;
}

function changed(entry: FileEntry): string {
  return ago(entry.modified, { dateAfterDays: 7 }) || "—";
}

function inside(entry: FileEntry): string {
  if (entry.kind !== "folder") return sizeText(entry.size);
  if (entry.items == null) return "—";
  return entry.items === 0 ? "empty" : count(entry.items, "item");
}

function stop(event: { stopPropagation: () => void }) {
  event.stopPropagation();
}

/** Whether a key press belongs to a field, a menu or a pop-up rather than the page. */
function typingIn(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  if (!element?.closest) return false;
  return Boolean(
    element.closest(
      'input, textarea, select, [contenteditable=""], [contenteditable="true"], ' +
        "[role=dialog], [role=menu]"
    )
  );
}

function EntryIcon({ entry, active }: { entry: FileEntry; active?: boolean }) {
  const className = cn("size-4 flex-none", active ? "text-brand-hover" : "text-muted-foreground");
  if (entry.kind === "folder") return <IconFolder className={className} aria-hidden />;
  if (entry.kind === "link") return <IconLink className={className} aria-hidden />;
  const Icon = entry.video ? IconMovie : IconFile;
  return <Icon className={className} aria-hidden />;
}

function Tag({ tone, title, children }: { tone?: "amber"; title?: string; children: string }) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex items-center rounded border px-1.5 text-[0.8125rem] font-normal",
        tone === "amber"
          ? "border-amber-400/60 bg-amber-500/20 text-amber-200"
          : "border-border text-foreground-3"
      )}
    >
      {children}
    </span>
  );
}

/** What is known about a title or season folder besides what the disk lists. */
interface Marks {
  /** On the remote server at the last saved comparison; null is "not known". */
  remote: boolean | null;
  /** Video files in a nested folder. */
  nested: number;
  /** Episodes still named TBA, and how many have a title ready. */
  tba: { count: number; ready: number };
}

const NO_TBA = { count: 0, ready: 0 };

type TitleFilter = "all" | "remote" | "local" | "nested" | "titles";

function EntryTags({
  entry,
  busy,
  cut,
  marks,
}: {
  entry: FileEntry;
  busy: boolean;
  cut: boolean;
  marks?: Marks;
}) {
  return (
    <>
      {marks?.remote != null && (
        <span
          role="img"
          aria-label={marks.remote ? "On remote" : "Only here"}
          title={
            marks.remote
              ? "On remote · Also on the remote server at the last comparison"
              : "Only here · Only on the media server at the last comparison"
          }
        >
          <LocationIcon remote={marks.remote} />
        </span>
      )}
      {marks && <NestedTag count={marks.nested} />}
      {marks && <TitlesTag count={marks.tba.count} ready={marks.tba.ready} />}
      {cut && <Tag title="Cut. Paste it in another folder to move it.">Cut</Tag>}
      {busy && (
        <Tag tone="amber" title={BUSY_LOCK}>
          Sync running
        </Tag>
      )}
      {entry.leftover && (
        <Tag tone="amber" title="Left behind by a move that was cut short. Safe to delete.">
          Leftover
        </Tag>
      )}
      {entry.kind === "link" && <Tag title={LINK_LOCK}>Link</Tag>}
    </>
  );
}

/**
 * The ⋯ on a row: the row's own menu, the one a right click opens when the
 * row is not one of several picked. The wrapper swallows the click and the key
 * press: a menu is drawn outside the row but still bubbles to it, and would
 * open the folder.
 */
function EntryMenu({ name, spec }: { name: string; spec: MenuSpec }) {
  return (
    <span className="flex-none" onClick={stop} onKeyDown={stop}>
      <DropdownMenu>
        <DropdownMenuTrigger
          aria-label={`Actions for ${name}`}
          className={cn(
            "grid size-7 place-items-center rounded-md text-muted-foreground transition-opacity",
            "hover:bg-accent hover:text-foreground focus-visible:opacity-100 data-[popup-open]:opacity-100",
            "pointer-fine:opacity-75 pointer-fine:group-hover/row:opacity-100"
          )}
        >
          <IconDotsVertical className="size-4" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-auto min-w-44">
          <MenuItems spec={spec} kind="dropdown" />
        </DropdownMenuContent>
      </DropdownMenu>
    </span>
  );
}

/* ------------------------------------------------------------- the tree */

interface TreeShared {
  library: FileLibrary;
  path: string;
  cutPaths: ReadonlySet<string>;
  onOpen: (path: string) => void;
  /** The row's own menu, and what a right click on it opens. */
  menuFor: (entry: FileEntry, busy: boolean) => MenuSpec;
  contextFor: (entry: FileEntry, busy: boolean) => MenuSpec;
  marksFor: (entry: FileEntry) => Marks | undefined;
}

function TreeRow({
  entry,
  selected,
  inBranch,
  busy,
  cut,
  marks,
  lead,
  onClick,
  menu,
  context,
}: {
  entry: FileEntry;
  selected: boolean;
  inBranch: boolean;
  busy: boolean;
  cut: boolean;
  marks?: Marks;
  /** What sits before the icon: the chevron, or nothing. */
  lead?: React.ReactNode;
  onClick: () => void;
  menu: MenuSpec;
  context: () => MenuSpec;
}) {
  return (
    <MenuTarget
      menu={context}
      render={
        <div
          role="button"
          ref={inBranch && selected ? revealRow : undefined}
          tabIndex={0}
          onClick={onClick}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              onClick();
            }
          }}
          className={cn(
            "group/row explore-row relative flex cursor-pointer items-start gap-[9px] rounded-[7px] py-1.5 pr-1 pl-1.5",
            "hover:bg-elevated",
            selected && "bg-brand/20 shadow-[inset_0_0_0_1px_var(--brand)]",
            inBranch && !selected && "bg-brand/7",
            !selected && !inBranch && "data-[menu-open]:bg-elevated",
            cut && "opacity-55"
          )}
        />
      }
    >
      {lead}
      <div className="mt-0.5 flex-none">
        <EntryIcon entry={entry} active={inBranch} />
      </div>
      <div className="ex-entry">
        <div className="ex-title">
          <span
            className={cn(
              "min-w-0 flex-1 truncate text-sm",
              selected ? "font-medium text-foreground" : "text-foreground-2"
            )}
          >
            {entry.name}
          </span>
          <span className="ex-tags">
            <EntryTags entry={entry} busy={busy} cut={cut} marks={marks} />
          </span>
        </div>
        <div className="ex-meta">
          <span className="min-w-0 flex-1 truncate">
            <span>Changed </span>
            {changed(entry)}
          </span>
          <span className="flex-none text-foreground-2">{inside(entry)}</span>
        </div>
      </div>
      <EntryMenu name={entry.name} spec={menu} />
    </MenuTarget>
  );
}

/** The folders inside one title, read when the title is opened out. */
function TreeKids({ title, shared }: { title: FileEntry; shared: TreeShared }) {
  const { library, path, cutPaths, onOpen, menuFor, contextFor, marksFor } = shared;
  const kids = useLocalFiles(library, title.path);
  const found = kids.data;
  const loaded = found?.library === library && found.path === title.path;

  if (!found || !loaded) {
    return kids.isError ? (
      <p className="py-2 text-[0.8125rem] text-muted-foreground">
        {errorText(kids.error, "Could not read this folder.")}
      </p>
    ) : (
      <Skeleton className="my-1 h-9 w-full" />
    );
  }
  const folders = found.entries.filter((entry) => entry.kind === "folder");
  if (folders.length === 0) {
    return <p className="py-2 text-[0.8125rem] text-muted-foreground">No folders inside</p>;
  }
  return (
    <>
      {folders.map((kid) => (
        <div key={kid.path} className="explore-kid">
          <TreeRow
            entry={kid}
            selected={path === kid.path || path.startsWith(`${kid.path}/`)}
            inBranch={path === title.path || path.startsWith(`${title.path}/`)}
            busy={found.busy}
            cut={cutPaths.has(kid.path)}
            marks={marksFor(kid)}
            onClick={() => onOpen(kid.path)}
            menu={menuFor(kid, found.busy)}
            context={() => contextFor(kid, found.busy)}
          />
        </div>
      ))}
    </>
  );
}

function LocalDiskInfo({ info, remote }: { info?: FileLibraryInfo; remote?: FileFacts["remote"] }) {
  const free = info?.free_bytes;
  const total = info?.total_bytes;
  const percent = free != null && total ? Math.round((100 * free) / total) : null;
  return (
    <Popover>
      <PopoverTrigger
        className="ex-library-info"
        aria-label="Local files, disk space and last comparison"
      >
        Local files <IconInfoCircle className="size-4 text-muted-foreground" aria-hidden />
      </PopoverTrigger>
      <PopoverContent align="start" className="max-w-[calc(100vw-2rem)] gap-2 p-4">
        <PopoverTitle className="flex justify-between gap-2">
          Local disk
          {percent != null && <span className="text-emerald-300">{percent}% free</span>}
        </PopoverTitle>
        {percent != null && (
          <div aria-hidden className="h-1.5 overflow-hidden rounded-full bg-white/10">
            <div className="h-full bg-emerald-400" style={{ width: `${percent}%` }} />
          </div>
        )}
        <p>
          {free == null
            ? "Disk space unavailable"
            : `${sizeText(free)} free${total ? " of " + sizeText(total) : ""}`}
        </p>
        {remote && (
          <p className="border-t border-border pt-2 text-[0.8125rem] text-muted-foreground">
            {remote.known
              ? `Compared with remote ${remote.when ?? "at last check"}`
              : "No saved comparison"}
          </p>
        )}
      </PopoverContent>
    </Popover>
  );
}

function LocalTree({
  className,
  rootControls,
  picked,
  onPick,
  flat,
  titles,
  total,
  loading,
  emptyMessage,
  expanded,
  onToggle,
  onCollapseAll,
  menu,
  shared,
}: {
  className?: string;
  /** What a right click on the space around the titles opens. */
  menu?: () => MenuSpec | null;
  rootControls: React.ReactNode;
  picked: ReadonlySet<string>;
  onPick: (entry: FileEntry) => void;
  /** Movies have no season folders worth opening out in the tree. */
  flat: boolean;
  titles: FileEntry[];
  total: number;
  loading: boolean;
  emptyMessage: React.ReactNode;
  expanded: Set<string>;
  onToggle: (name: string) => void;
  onCollapseAll: () => void;
  shared: TreeShared;
}) {
  const { path, cutPaths, onOpen, menuFor, contextFor, marksFor } = shared;
  const top = path.split("/")[0];
  return (
    <aside
      className={cn(
        "flex min-w-0 flex-col border-r border-border bg-sidebar explore-thread",
        "ex-tree",
        className
      )}
    >
      <div className="ex-treehead">
        {rootControls}
        {!rootControls && <span>Local files</span>}
        <span className="ex-total">
          {titles.length === total ? total : `${titles.length} / ${total}`}
        </span>
        {!flat && titles.length > 0 && (
          <ExpandAll open={expanded.size > 0} onToggle={onCollapseAll} />
        )}
        <div className="ex-columns" aria-hidden="true">
          <span>Status</span>
          <span>Modified</span>
          <span>Contents</span>
        </div>
      </div>

      <MenuScrollArea menu={menu} className="min-h-0 flex-1">
        <div className="p-1.5">
          {loading ? (
            <div className="flex flex-col gap-1.5 p-1">
              {[1, 2, 3, 4, 5, 6].map((n) => (
                <Skeleton key={n} className="h-11 w-full" />
              ))}
            </div>
          ) : titles.length === 0 ? (
            <div className="ex-empty">{emptyMessage}</div>
          ) : (
            titles.map((entry) => {
              const folder = entry.kind === "folder";
              const isOpen = !flat && folder && expanded.has(entry.name);
              const inBranch = top === entry.name && path !== "";
              return (
                <div
                  key={entry.path}
                  className="explore-group"
                  data-open={isOpen}
                  data-active={inBranch}
                >
                  <TreeRow
                    entry={entry}
                    selected={path === entry.path || (!path && picked.has(entry.path))}
                    inBranch={inBranch}
                    busy={entry.busy}
                    cut={cutPaths.has(entry.path)}
                    marks={marksFor(entry)}
                    onClick={() => {
                      if (folder) onOpen(entry.path);
                      else if (!path && !entry.busy && entry.kind !== "link") onPick(entry);
                    }}
                    menu={menuFor(entry, entry.busy)}
                    context={() => contextFor(entry, entry.busy)}
                    lead={
                      <>
                        {!path && (
                          <span onClick={stop} onKeyDown={stop} className="ex-tick">
                            {!entry.busy && entry.kind !== "link" && (
                              <Checkbox
                                checked={picked.has(entry.path)}
                                onCheckedChange={() => onPick(entry)}
                                aria-label={`Select ${entry.name}`}
                              />
                            )}
                          </span>
                        )}
                        {flat ? undefined : folder ? (
                          <button
                            type="button"
                            aria-label={isOpen ? `Collapse ${entry.name}` : `Expand ${entry.name}`}
                            onClick={(event) => {
                              event.stopPropagation();
                              onToggle(entry.name);
                            }}
                            className="ex-toggle flex-none text-muted-foreground"
                            onKeyDown={(event) => event.stopPropagation()}
                            aria-expanded={isOpen}
                          >
                            <IconChevronRight
                              className={cn("size-3.5 transition-transform", isOpen && "rotate-90")}
                            />
                          </button>
                        ) : (
                          <span className="w-3.5 flex-none" />
                        )}
                      </>
                    }
                  />
                  {isOpen && (
                    <div className="ex-branch">
                      <button
                        type="button"
                        aria-label={`Collapse ${entry.name}`}
                        onClick={() => onToggle(entry.name)}
                        className="explore-thread-hit"
                      />
                      <TreeKids title={entry} shared={shared} />
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </MenuScrollArea>
    </aside>
  );
}

/* ---------------------------------------------------- what can be done */

interface PanelAction extends ActionProps {
  key: string;
}

function Panel({
  onChoose,
  kind,
  title,
  where,
  facts,
  groups,
}: {
  onChoose: () => void;
  kind: string;
  title: string;
  where: string;
  facts: Array<[string, string]>;
  groups: Array<{ label: string; note?: string; actions: PanelAction[] }>;
}) {
  return (
    <>
      <div className="ex-subject flex-none border-b border-border px-4.5 py-4">
        <p className="text-[0.8125rem] font-medium text-foreground-2">{kind}</p>
        <h2 className="mt-1.5 font-display text-[1.1875rem] leading-tight font-medium break-words text-foreground">
          {title}
        </h2>
        {where !== title && (
          <p className="mt-2 font-mono text-[0.8125rem] break-words text-foreground-3">{where}</p>
        )}
      </div>
      <ScrollArea className="min-h-0 flex-1">
        <div className="ex-inspector">
          <Facts items={facts} />
          {groups
            .filter((group) => group.actions.length > 0)
            .map((group) => (
              <section key={group.label} className="flex flex-col gap-2">
                <p className="text-[0.8125rem] font-medium text-foreground-2">{group.label}</p>
                {group.note && (
                  <p className="text-[0.8125rem] leading-snug text-muted-foreground">
                    {group.note}
                  </p>
                )}
                {group.actions.map(({ key, ...action }) => (
                  <Action
                    key={key}
                    {...action}
                    onClick={() => {
                      onChoose();
                      action.onClick();
                    }}
                  />
                ))}
              </section>
            ))}
          <p className="text-[0.8125rem] leading-snug text-muted-foreground">
            Every change is shown for review before it runs, and is recorded in Activity. Nothing is
            ever written over.
          </p>
        </div>
      </ScrollArea>
    </>
  );
}

function Hint({ keys, label }: { keys: string[]; label: string }) {
  return (
    <span className="flex items-center gap-1">
      {keys.map((key) => (
        <kbd
          key={key}
          className="rounded border border-border bg-card px-[5px] py-px text-[0.8125rem] leading-[13px] text-foreground-2"
        >
          {key}
        </kbd>
      ))}
      {label}
    </span>
  );
}

function clipWords(clip: Clip): string {
  const what =
    clip.items.length === 1 ? `“${clip.items[0].name}”` : count(clip.items.length, "item");
  return `${what} ${clip.mode === "cut" ? "cut" : "copied"}`;
}

/* ------------------------------------------------------------- the page */

interface ExploreLocalProps {
  library: FileLibrary;
  path: string;
  /** `titles`: open on Needs titles — the titles-ready alert links here. */
  initialFilter?: string;
  /**
   * A sync that replaced edited files in the open folder, and the edit they
   * lost: Edit tracks opens on those files with that edit's choices filled
   * in. The "edited file replaced" alert links here.
   */
  reapply?: { transfer: string; job: string };
}

/** The Local view, inside the one right-click menu its rows share. */
export function ExploreLocal(props: ExploreLocalProps) {
  return (
    <RowMenus>
      <LocalView {...props} />
    </RowMenus>
  );
}

function LocalView({ library, path, initialFilter, reapply }: ExploreLocalProps) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const flat = library === "movies";
  const label = LIBRARIES.find((one) => one.id === library)?.label ?? "Library";

  const root = useLocalFiles(library, "");
  const listing = useLocalFiles(library, path);
  const data = listing.data;

  // Kept versions of the open title: one request per title, read by every
  // row of it. Nothing is asked at the top of a library, where rows are titles.
  const keptTitle = path ? path.split("/")[0] : null;
  const keptQuery = useBackupsForMedia(library, keptTitle);
  const keptEpisodes = keptQuery.data?.folder === keptTitle ? keptQuery.data?.episodes : undefined;
  const [keptScope, setKeptScope] = useState<KeptScope | null>(null);
  const [backUp, setBackUp] = useState<BackUpScope | null>(null);
  const backUpFiles = (files: FileEntry[]) =>
    setBackUp({ library, paths: files.map((file) => file.path) });
  // A restore that finishes in the background refreshes this listing.
  useBackupRunEvents();
  // While the next folder loads, the last one stays on screen but is not acted on.
  const settled = data?.library === library && data.path === path;
  const rootSettled = root.data?.library === library && root.data.path === "";

  const [view, setView] = useState<ViewMode>("list");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<TitleFilter>(
    initialFilter === "titles" && hasTitles(library) ? "titles" : "all"
  );
  const [sort, setSort] = useState<"name" | "recent">("name");
  const [expanded, setExpanded] = useState<Set<string>>(
    () => new Set(path ? [path.split("/")[0]] : [])
  );
  // Ticks belong to one folder: opening another one starts with none.
  const [pick, setPick] = useState<{ at: string; paths: Set<string> }>(() => ({
    at: path,
    paths: new Set(),
  }));
  const [limit, setLimit] = useState(PAGE);
  // The toolbar's search belongs to the title list, which a narrow screen hides
  // while a folder is open. There the folder gets a search of its own.
  const onePane = useMediaQuery("(max-width: 63.999rem)");
  const [find, setFind] = useState<{ at: string; text: string } | null>(null);
  const finding = onePane && find?.at === path;
  const needle = finding ? (find?.text ?? "").trim().toLowerCase() : "";
  const [pop, setPop] = useState<FilesPopState | null>(null);
  const [draggingFiles, setDraggingFiles] = useState(false);
  const [upload, setUpload] = useState<UploadTarget | null>(null);
  // The picture on screen in the preview, and the folder it was opened in.
  const [picture, setPicture] = useState<{ at: string; path: string } | null>(null);
  const [panelOpen, setPanelOpen] = useState(false);

  const clip = useFileClipboard((state) => state.clip);
  const holdClip = useFileClipboard((state) => state.hold);
  const clearClip = useFileClipboard((state) => state.clear);

  const open = (next: string) => {
    setPick({ at: next, paths: new Set() });
    setLimit(PAGE);
    if (next) {
      const title = next.split("/")[0];
      setExpanded((now) => (now.has(title) ? now : new Set(now).add(title)));
    }
    navigate({
      to: "/media/$type",
      params: { type: library },
      search: { view: "local", ...(next ? { path: next } : {}) },
    });
  };

  const socket = useSocket();
  // A run that ends, here or in another tab, changes what is on the disk.
  useEffect(() => {
    if (!socket) return;
    const update = (job: FileJob) => {
      if (job?.status && job.status !== "running") {
        queryClient.invalidateQueries({ queryKey: ["local-files"] });
        // The same disk is what the Remote view compares, what the media index
        // lists and what Backups just took in: none of them may show the old state.
        for (const key of ["explore", "library", "backups", "storage"]) {
          queryClient.invalidateQueries({ queryKey: [key] });
        }
      }
    };
    socket.on("local_files_job", update);
    return () => {
      socket.off("local_files_job", update);
    };
  }, [queryClient, socket]);

  /* ---- what is known about each title beyond the folder itself ---- */

  const changedOnDisk = useCallback(
    () => void queryClient.invalidateQueries({ queryKey: ["local-files"] }),
    [queryClient]
  );
  const factsQuery = useLocalFacts(library);
  const facts = factsQuery.data?.library === library ? factsQuery.data : undefined;
  const withTitles = hasTitles(library);
  const titleTools = useTitleRenames(library, changedOnDisk);
  const tools = useLocalTools(library, changedOnDisk);

  // A rename of TBA episodes, here or by Sonarr's notice, changes file names.
  useEffect(() => {
    if (!socket) return;
    socket.on("rename_completed", changedOnDisk);
    socket.on("rename_library_finished", changedOnDisk);
    return () => {
      socket.off("rename_completed", changedOnDisk);
      socket.off("rename_library_finished", changedOnDisk);
    };
  }, [changedOnDisk, socket]);

  const titleStatus = titleTools.status;
  const titleNamed = titleTools.named;
  /** A title folder, or one season folder inside it. Deeper folders have no marks. */
  const marksAt = useCallback(
    (title: string, season: string | null): Marks => {
      const fact = facts?.titles[title];
      // The file records count TBA episodes; before a library is indexed the
      // count read from the disk just now stands in for them.
      const tba = withTitles
        ? titleCounts(
            season === null ? fact?.tba : fact?.tba_seasons[season],
            titleStatus?.[title],
            facts?.read_at,
            season ?? undefined,
            namedFor(titleNamed, title)
          )
        : NO_TBA;
      return season === null
        ? { remote: fact?.remote ?? null, nested: fact?.nested ?? 0, tba }
        : { remote: null, nested: fact?.seasons[season] ?? 0, tba };
    },
    [facts, withTitles, titleStatus, titleNamed]
  );
  const marksFor = useCallback(
    (entry: FileEntry): Marks | undefined => {
      if (entry.kind !== "folder") return undefined;
      const parts = entry.path.split("/");
      if (parts.length === 1) return marksAt(parts[0], null);
      return parts.length === 2 && !flat ? marksAt(parts[0], parts[1]) : undefined;
    },
    [marksAt, flat]
  );

  const allTitles = useMemo(
    () => (rootSettled ? (root.data?.entries ?? []) : []),
    [rootSettled, root.data]
  );
  const matches = useCallback(
    (entry: FileEntry, which: TitleFilter): boolean => {
      if (which === "all") return true;
      const marks = marksFor(entry);
      if (!marks) return false;
      if (which === "remote") return marks.remote === true;
      if (which === "local") return marks.remote === false;
      if (which === "nested") return marks.nested > 0;
      return marks.tba.count > 0 || marks.tba.ready > 0;
    },
    [marksFor]
  );
  // "Only here" needs a recent comparison: an old one cannot say a title is gone.
  const filters = useMemo(() => {
    const list: ExploreFilter<TitleFilter>[] = [{ id: "all", label: "All" }];
    if (facts?.remote.known) {
      const asOf = `By the last comparison in the Remote view, ${facts.remote.when ?? "some time ago"}.`;
      list.push({ id: "remote", label: "On remote", title: asOf, icon: <LocationIcon remote /> });
      if (facts.remote.fresh) {
        list.push({
          id: "local",
          label: "Only here",
          title: asOf,
          icon: <LocationIcon remote={false} />,
        });
      }
    }
    list.push({ id: "nested", label: "Nested", issue: "repair" });
    if (withTitles) list.push({ id: "titles", label: "Needs titles", issue: "titles" });
    return list;
  }, [facts, withTitles]);
  const filterCounts = useMemo(() => {
    const out: Record<string, number> = {};
    for (const one of filters) {
      out[one.id] = allTitles.filter((entry) => matches(entry, one.id)).length;
    }
    return out;
  }, [filters, allTitles, matches]);
  // A filter that is no longer offered (the comparison aged) falls back to All.
  const activeFilter = filters.some((one) => one.id === filter) ? filter : "all";

  const titles = useMemo(() => {
    const needle = query.trim().toLowerCase();
    let found = needle
      ? allTitles.filter((entry) => entry.name.toLowerCase().includes(needle))
      : allTitles;
    if (activeFilter !== "all") found = found.filter((entry) => matches(entry, activeFilter));
    if (sort === "name") return found;
    return [...found].sort((a, b) => (toMs(b.modified) ?? 0) - (toMs(a.modified) ?? 0));
  }, [allTitles, query, sort, activeFilter, matches]);

  const entries = useMemo(() => (settled ? (data?.entries ?? []) : []), [settled, data]);
  const listed = useMemo(
    () => (needle ? entries.filter((entry) => entry.name.toLowerCase().includes(needle)) : entries),
    [entries, needle]
  );
  const hasFiles = entries.some((entry) => entry.kind === "file");
  // The pictures of the open folder, in the order the list shows them.
  const pictures = useMemo(() => listed.filter((entry) => entry.picture), [listed]);
  const pictureShown = picture && picture.at === path ? picture.path : null;
  const preview = (entry: FileEntry) => setPicture({ at: path, path: entry.path });
  const compare = hasFiles && view === "compare";
  // Read only comparisons already in memory. Opening Local must never fetch a
  // season. A title on both servers says nothing about an individual episode.
  const remoteCopies = useMemo(() => {
    const copies = new Map<string, boolean>();
    if (!path || !compare) return copies;
    const title = path.split("/")[0];
    const compared = queryClient.getQueriesData<ExploreSeason>({
      queryKey: ["explore", "season", library, title],
      predicate: ({ state }) => !state.isInvalidated && state.status === "success",
    });
    if (!compared.length) return copies;
    const files = new Map(entries.map((entry) => [entry.path, entry]));
    for (const [, season] of compared) {
      for (const pair of season?.episodes ?? []) {
        const entry = pair.local_path && files.get(pair.local_path);
        if (!entry || entry.size !== pair.local_size) continue;
        const modified = toMs(entry.modified);
        if (modified === null || Math.floor(modified / 1000) !== pair.local_mtime) continue;
        copies.set(entry.path, !!pair.remote_name);
      }
    }
    return copies;
  }, [compare, entries, library, path, queryClient]);
  // Both lists double as the file picker. Never include a filtered-out
  // title or file in Select all or a keyboard action.
  const shown = path ? listed.slice(0, limit) : titles;
  const busyHere = Boolean(settled && data?.busy);

  const lockOf = (entry: FileEntry): string =>
    entry.kind === "link" ? LINK_LOCK : entry.busy || busyHere ? BUSY_LOCK : "";

  const picked = pick.at === path ? pick.paths : NO_PATHS;
  const pickedEntries = (path ? listed : titles).filter(
    (entry) => picked.has(entry.path) && !lockOf(entry)
  );
  const pickable = shown.filter((entry) => !lockOf(entry));
  const allOn = pickable.length > 0 && pickable.every((entry) => picked.has(entry.path));
  const someOn = !allOn && pickedEntries.length > 0;
  const pickedBytes = pickedEntries.reduce((sum, entry) => sum + (entry.size ?? 0), 0);
  const pickedFolders = pickedEntries.filter((entry) => entry.kind === "folder").length;

  const toggle = (entry: FileEntry) =>
    setPick((now) => {
      const paths = new Set(now.at === path ? now.paths : []);
      if (paths.has(entry.path)) paths.delete(entry.path);
      else paths.add(entry.path);
      return { at: path, paths };
    });
  const toggleAll = () =>
    setPick({ at: path, paths: allOn ? new Set() : new Set(pickable.map((entry) => entry.path)) });
  const clearPicks = () => setPick({ at: path, paths: new Set() });

  const cutPaths = useMemo<ReadonlySet<string>>(
    () =>
      clip?.mode === "cut" && clip.library === library
        ? new Set(clip.items.map((item) => item.path))
        : NO_PATHS,
    [clip, library]
  );

  const crumbs = path ? path.split("/") : [];
  const where = [label, ...crumbs].join(" / ");
  const info = (data ?? root.data)?.libraries.find((one) => one.id === library);
  const rehearsal = Boolean((data ?? root.data)?.rehearsal);
  const latest = (data ?? root.data)?.job ?? null;
  const running = latest?.status === "running" ? latest : null;

  /* ---- actions: each one only opens the pop-up or takes a note ---- */

  const cut = (items: FileEntry[]) => {
    if (!items.length) return;
    holdClip("cut", library, items);
    clearPicks();
  };
  const copy = (items: FileEntry[]) => {
    if (!items.length) return;
    holdClip("copy", library, items);
    clearPicks();
  };
  const rename = (entry: FileEntry) => setPop({ kind: "name", action: "rename", library, entry });
  const remove = (items: FileEntry[]) => {
    if (!items.length) return;
    setPop({
      kind: "review",
      request: { action: "delete", library, items: items.map((entry) => entry.path) },
    });
  };
  const newFolder = () => setPop({ kind: "name", action: "mkdir", library, path, where });
  /** Send files from this device into the open folder, or beside one video in it. */
  const uploadOff = !path
    ? "Open a title first. Files are not uploaded loose into the library folder."
    : !settled
      ? "Still reading this folder."
      : busyHere
        ? BUSY_LOCK
        : "";
  const uploadHere = (beside?: FileEntry, files?: File[]) =>
    setUpload({
      library,
      path,
      where,
      videos: entries.filter((entry) => entry.video).map((entry) => entry.name),
      beside: beside?.name,
      files,
    });
  const closeUpload = () => {
    setUpload(null);
    queryClient.invalidateQueries({ queryKey: ["local-files"] });
  };
  const paste = (action: "move" | "copy" | "merge") => {
    if (!clip) return;
    setPop({
      kind: "review",
      request: {
        action,
        library: clip.library,
        items: clip.items.map((item) => item.path),
        to_library: library,
        to_path: path,
      },
    });
  };

  /** The open folder, as a thing that can itself be renamed, cut or deleted. */
  const here: FileEntry | null = path
    ? {
        name: crumbs[crumbs.length - 1],
        path,
        kind: "folder",
        size: null,
        items: settled ? entries.length : null,
        modified: null,
        video: false,
        picture: false,
        leftover: false,
        busy: busyHere,
      }
    : null;

  const closePop = (next: FilesPopState | null) => {
    setPop(next);
    if (next === null) queryClient.invalidateQueries({ queryKey: ["local-files"] });
  };

  const started = (job: FileJob) => {
    queryClient.setQueryData(["local-files-job", job.job_id], job);
    const request: FileRequest | null = pop?.kind === "review" ? pop.request : null;
    clearPicks();
    if (request) {
      // What was cut is on its way: the note of it is spent.
      if ((request.action === "move" || request.action === "merge") && clip?.mode === "cut") {
        clearClip();
      }
      // The folder on screen is the one being renamed, moved or deleted: step out of it.
      const gone =
        request.action === "rename"
          ? [request.item]
          : request.action === "move" || request.action === "merge" || request.action === "delete"
            ? request.items
            : [];
      const left =
        request.library === library
          ? gone.find((item) => path === item || path.startsWith(`${item}/`))
          : undefined;
      if (left !== undefined) open(parentOf(left));
    }
    setPop({ kind: "job", jobId: job.job_id });
  };

  /* ---- what the clipboard can do in this folder ---- */

  const clipHere =
    clip !== null &&
    clip.library === library &&
    clip.items.every((item) => parentOf(item.path) === path);
  const clipIsThis =
    clip !== null && clip.library === library && clip.items.some((item) => item.path === path);
  const pasteOff = !clip
    ? ""
    : !settled
      ? "Still reading this folder."
      : busyHere
        ? BUSY_LOCK
        : clipHere
          ? clip.mode === "cut"
            ? "It is already in this folder. Open another one."
            : "A copy cannot go next to its original. Open another folder."
          : "";
  const canMerge =
    clip !== null &&
    clip.mode === "cut" &&
    path !== "" &&
    !clipIsThis &&
    clip.items.every((item) => item.kind === "folder");

  const clipActions: PanelAction[] = clip
    ? [
        {
          key: "paste",
          Icon: IconClipboard,
          title: clip.mode === "cut" ? "Paste here (move)" : "Paste here (copy)",
          detail:
            clip.mode === "cut"
              ? `Moves it into ${where}.`
              : `Puts a checked copy in ${where}. The original stays.`,
          onClick: () => paste(clip.mode === "cut" ? "move" : "copy"),
          primary: true,
          off: pasteOff,
        },
        ...(canMerge
          ? [
              {
                key: "merge",
                Icon: IconArrowMerge,
                title: "Merge into this folder",
                detail:
                  "Puts what is inside the cut folder into this one, for a title or season split in two.",
                onClick: () => paste("merge"),
                off: !settled ? "Still reading this folder." : busyHere ? BUSY_LOCK : "",
              },
            ]
          : []),
        {
          key: "clear",
          Icon: IconX,
          title: "Forget it",
          detail: "Clears what was cut or copied. Nothing has changed on the disk.",
          onClick: clearClip,
        },
      ]
    : [];

  const one = pickedEntries.length === 1 ? pickedEntries[0] : null;
  const subject = pickedEntries.length ? pickedEntries : here && settled && !busyHere ? [here] : [];
  const subjectIsFolder = pickedEntries.length === 0;
  const renameTarget = one ?? (subjectIsFolder ? subject[0] : undefined);
  const itemActions: PanelAction[] = subject.length
    ? [
        {
          key: "cut",
          Icon: IconScissors,
          title: "Cut",
          detail: "Then open another folder and paste to move it there.",
          onClick: () => cut(subject),
        },
        {
          key: "copy",
          Icon: IconCopy,
          title: "Copy",
          detail: "Then paste to make a checked copy. The original stays.",
          onClick: () => copy(subject),
        },
        ...(renameTarget
          ? [
              {
                key: "rename",
                Icon: IconPencil,
                title: "Rename",
                detail: renameTarget.video
                  ? "Subtitles and artwork with the same name are renamed with it."
                  : "Only the name changes.",
                onClick: () => rename(renameTarget),
              },
            ]
          : []),
        {
          key: "delete",
          Icon: IconTrash,
          title: "Delete",
          detail: "Moves to Backups by default. Requires your password.",
          onClick: () => remove(subject),
          danger: true,
        },
      ]
    : [];

  const keptTotal = keptEpisodes ? (keptQuery.data?.total ?? 0) : 0;
  const backupActions: PanelAction[] =
    keptTitle && keptTotal > 0
      ? [
          {
            key: "kept",
            Icon: IconHistory,
            title: `Backups (${keptTotal})`,
            detail: "Earlier versions of files in this title. Compare, restore or undo a restore.",
            onClick: () =>
              setKeptScope({ mediaType: library, folder: keptTitle, key: null, label: keptTitle }),
          },
        ]
      : [];
  const folderActions: PanelAction[] = [
    {
      key: "mkdir",
      Icon: IconFolderPlus,
      title: "New folder",
      detail: `Made in ${where}.`,
      onClick: newFolder,
      off: !settled ? "Still reading this folder." : busyHere ? BUSY_LOCK : "",
    },
    {
      key: "upload",
      Icon: IconUpload,
      title: "Upload files",
      detail: path
        ? `From this device into ${where}: video, subtitles, audio, artwork, .nfo, .strm.`
        : "Open a title to upload into it.",
      onClick: () => uploadHere(),
      off: uploadOff,
    },
  ];

  /* ---- the tools that read or change the files themselves ---- */

  const titleName = crumbs[0] ?? "";
  // The alert's link: once the folder is listed, open Edit tracks on the files
  // that sync replaced here and that lost this edit. Once per link, and never
  // on a file that is busy or not there.
  const reapplyDone = useRef<string | null>(null);
  const openEditTracks = tools.openEditTracks;
  const replacedEdits = useReplacedEdits(reapply?.transfer ?? null);
  useEffect(() => {
    if (!reapply || !settled || !titleName) return;
    if (replacedEdits.isPending) return;
    const token = `${path}|${reapply.transfer}|${reapply.job}`;
    if (reapplyDone.current === token) return;
    reapplyDone.current = token;
    const wanted = (replacedEdits.data ?? [])
      .filter((one) => one.folder === path && (one.edit_job_id ?? "") === reapply.job)
      .map((one) => one.name);
    if (wanted.length === 0) {
      toast.info("Nothing to re-apply in this folder.", {
        description: "The file history has no edited file that sync replaced here.",
      });
      return;
    }
    const found = entries.filter((one) => one.video && wanted.includes(one.name));
    if (found.length === 0) {
      toast.info(
        wanted.length === 1
          ? "That file is no longer in this folder."
          : "Those files are no longer in this folder.",
        { description: wanted[0] }
      );
      return;
    }
    if (found.length < wanted.length) {
      toast.info(`${wanted.length - found.length} of ${wanted.length} files are no longer here.`);
    }
    const label =
      flat && found.length === 1
        ? "Movie file"
        : `${found.length} file${found.length === 1 ? "" : "s"}`;
    openEditTracks(trackScopeOf(titleName, label, found), reapply.job || "last");
  }, [
    reapply,
    settled,
    titleName,
    path,
    entries,
    flat,
    openEditTracks,
    replacedEdits.isPending,
    replacedEdits.data,
  ]);
  const titleOnlyHere = facts?.titles[titleName]?.remote === false;
  const remoteFor = (entry: FileEntry) =>
    remoteCopies.get(entry.path) ?? (entry.video && titleOnlyHere ? false : null);
  const unknownCopies =
    compare && shown.some((entry) => entry.kind === "file" && remoteFor(entry) === null);
  const seasonFolder = !flat && crumbs.length >= 2 ? crumbs[1] : null;
  const hereMarks = path ? marksAt(titleName, seasonFolder) : null;
  const nestedHere = hereMarks?.nested ?? 0;
  const tbaHere = hereMarks?.tba ?? NO_TBA;
  const oneVideo = one?.video ? one : null;
  const trackFiles = pickedEntries.length
    ? pickedEntries.filter((entry) => entry.video)
    : path
      ? listed.filter((entry) => entry.video && !lockOf(entry))
      : [];
  const editTracks = () =>
    tools.openEditTracks(
      trackScopeOf(
        titleName,
        pickedEntries.length
          ? `${count(trackFiles.length, "picked file")}`
          : flat
            ? trackFiles.length === 1
              ? "Movie file"
              : count(trackFiles.length, "file")
            : crumbs[crumbs.length - 1],
        trackFiles
      )
    );
  if (trackFiles.length) {
    backupActions.unshift({
      key: "backup",
      Icon: IconArchive,
      title:
        trackFiles.length === 1 ? "Back up now" : `Back up ${count(trackFiles.length, "file")} now`,
      detail: "Keeps a copy in Backups. The library stays as it is.",
      onClick: () => backUpFiles(trackFiles),
    });
  }
  const toolActions: PanelAction[] = [
    ...(oneVideo
      ? [
          {
            key: "inside",
            Icon: IconInfoCircle,
            title: "What’s inside",
            detail: "Picture, audio and subtitles of this file.",
            onClick: () => tools.openDetails(titleName, oneVideo),
          },
        ]
      : []),
    ...(trackFiles.length
      ? [
          {
            key: "tracks",
            Icon: IconAdjustmentsHorizontal,
            title: `Edit tracks of ${count(trackFiles.length, "file")}`,
            detail: "Tidy names, remove subtitles. Preview first.",
            onClick: editTracks,
          },
        ]
      : []),
    ...(!pickedEntries.length && nestedHere > 0
      ? [
          {
            key: "repair",
            Icon: IconTool,
            title: "Repair nested files",
            detail: `${count(nestedHere, "file")} inside a nested folder, where your media server cannot see ${nestedHere === 1 ? "it" : "them"}. Review first.`,
            onClick: () => tools.openRepair(titleName, seasonFolder),
          },
        ]
      : []),
    ...(!pickedEntries.length && (tbaHere.count > 0 || tbaHere.ready > 0)
      ? [
          {
            key: "titles",
            Icon: IconTag,
            title: "Episode titles",
            detail:
              tbaHere.ready > 0
                ? `${count(tbaHere.ready, "episode")} still named TBA can get ${tbaHere.ready === 1 ? "its" : "their"} real title, from Sonarr or TMDB. Review first.`
                : `${count(tbaHere.count, "episode")} still named TBA. See which titles exist yet.`,
            onClick: () => titleTools.review(titleName, seasonFolder),
          },
        ]
      : []),
  ];

  /* ---- menus: the ⋯ on a row, and what a right click opens ---- */

  /** One row on its own. */
  const entryMenu = (entry: FileEntry, busy: boolean): MenuSpec => {
    const locked = entry.kind === "link" ? LINK_LOCK : busy ? BUSY_LOCK : "";
    const off = Boolean(locked);
    const [title, second] = entry.path.split("/");
    const season = !flat && second !== undefined ? second : null;
    // Only a title folder and a season folder have marks, so `season` is theirs.
    const marks = marksFor(entry);

    const look: MenuEntry[] = [];
    if (entry.kind === "folder") {
      look.push({ key: "open", label: "Open", Icon: IconFolder, onClick: () => open(entry.path) });
    }
    if (entry.picture && parentOf(entry.path) === path) {
      look.push({
        key: "preview",
        label: "Preview",
        Icon: IconPhoto,
        onClick: () => preview(entry),
      });
    }
    if (entry.video) {
      look.push(
        {
          key: "inside",
          label: "What’s inside",
          Icon: IconInfoCircle,
          onClick: () => tools.openDetails(title, entry),
        },
        {
          key: "tracks",
          label: "Edit tracks",
          Icon: IconAdjustmentsHorizontal,
          onClick: () =>
            tools.openEditTracks(trackScopeOf(title, flat ? "Movie file" : "1 file", [entry])),
          off,
        },
        {
          key: "backup",
          label: "Back up now",
          Icon: IconArchive,
          onClick: () => backUpFiles([entry]),
          off,
        }
      );
      // Only where the folder on screen is the video's own: the upload goes there.
      if (settled && parentOf(entry.path) === path) {
        look.push({
          key: "attach",
          label: "Add subtitles",
          Icon: IconUpload,
          onClick: () => uploadHere(entry),
          off,
        });
      }
    }
    const fix: MenuEntry[] = [];
    if (marks && marks.nested > 0) {
      fix.push({
        key: "repair",
        label: "Repair nested files",
        Icon: IconTool,
        onClick: () => tools.openRepair(title, season),
      });
    }
    if (marks && marks.tba.count + marks.tba.ready > 0) {
      fix.push({
        key: "titles",
        label: "Episode titles",
        Icon: IconTag,
        onClick: () => titleTools.review(title, season),
      });
    }
    return {
      note: locked || undefined,
      groups: [
        look,
        fix,
        [
          { key: "rename", label: "Rename", Icon: IconPencil, onClick: () => rename(entry), off },
          { key: "cut", label: "Cut", Icon: IconScissors, onClick: () => cut([entry]), off },
          { key: "copy", label: "Copy", Icon: IconCopy, onClick: () => copy([entry]), off },
        ],
        [
          {
            key: "delete",
            label: "Delete",
            Icon: IconTrash,
            onClick: () => remove([entry]),
            off,
            danger: true,
          },
        ],
      ],
    };
  };

  /** Everything picked, together. */
  const pickedMenu = (): MenuSpec => {
    const items = count(pickedEntries.length, "item");
    return {
      groups: [
        trackFiles.length
          ? [
              {
                key: "tracks",
                label: `Edit tracks of ${count(trackFiles.length, "file")}`,
                Icon: IconAdjustmentsHorizontal,
                onClick: editTracks,
              },
              {
                key: "backup",
                label: `Back up ${count(trackFiles.length, "file")} now`,
                Icon: IconArchive,
                onClick: () => backUpFiles(trackFiles),
              },
            ]
          : [],
        [
          {
            key: "cut",
            label: `Cut ${items}`,
            Icon: IconScissors,
            onClick: () => cut(pickedEntries),
          },
          {
            key: "copy",
            label: `Copy ${items}`,
            Icon: IconCopy,
            onClick: () => copy(pickedEntries),
          },
        ],
        [
          {
            key: "delete",
            label: `Delete ${items}`,
            Icon: IconTrash,
            onClick: () => remove(pickedEntries),
            danger: true,
          },
        ],
        [{ key: "clear", label: "Clear selection", Icon: IconX, onClick: clearPicks }],
      ],
    };
  };

  /** A right click on a row acts on every picked row when it is one of several. */
  const rowMenu = (entry: FileEntry, busy: boolean): MenuSpec =>
    pickedEntries.length > 1 && pickedEntries.some((item) => item.path === entry.path)
      ? pickedMenu()
      : entryMenu(entry, busy);

  /** A right click on the space around the rows: the open folder itself. */
  const folderMenu = (): MenuSpec => ({
    note: clip && pasteOff ? pasteOff : undefined,
    groups: [
      clipActions.map(({ key, Icon, title, onClick, off }) => ({
        key,
        label:
          key === "clear" ? `Forget what was ${clip?.mode === "cut" ? "cut" : "copied"}` : title,
        Icon,
        onClick,
        off: Boolean(off),
      })),
      [
        {
          key: "mkdir",
          label: "New folder",
          Icon: IconFolderPlus,
          onClick: newFolder,
          off: !settled || busyHere,
        },
        {
          key: "upload",
          label: "Upload files",
          Icon: IconUpload,
          onClick: () => uploadHere(),
          off: Boolean(uploadOff),
        },
        {
          key: "all",
          label: allOn ? "Clear selection" : "Select all",
          Icon: allOn ? IconDeselect : IconSelectAll,
          onClick: toggleAll,
          off: !pickable.length,
        },
      ],
    ],
  });

  const fileBytes = entries.reduce((sum, entry) => sum + (entry.size ?? 0), 0);
  const panel = (
    <Panel
      onChoose={() => setPanelOpen(false)}
      kind={pickedEntries.length ? "Picked" : here ? "Folder" : "Library"}
      title={
        pickedEntries.length
          ? one
            ? one.name
            : `${pickedEntries.length} items picked`
          : here
            ? here.name
            : label
      }
      where={where}
      facts={
        pickedEntries.length
          ? [
              ["Items", `${pickedEntries.length}`],
              pickedFolders ? ["Folders", `${pickedFolders}`] : ["Size", sizeText(pickedBytes)],
            ]
          : [
              ["Items", settled ? `${entries.length}` : "—"],
              ["Files here", settled ? sizeText(fileBytes) : "—"],
              ["Free on disk", sizeText(info?.free_bytes)],
              ["Disk size", sizeText(info?.total_bytes)],
            ]
      }
      groups={[
        {
          label: "Clipboard",
          note: clip ? `${clipWords(clip)}. Review before pasting.` : undefined,
          actions: clipActions,
        },
        { label: "Backups", actions: backupActions },
        { label: "Media tools", actions: toolActions },
        {
          label: pickedEntries.length ? "File actions" : "This folder",
          note: !pickedEntries.length && here && busyHere ? BUSY_LOCK : undefined,
          actions: itemActions,
        },
        { label: "Add", actions: folderActions },
      ]}
    />
  );

  /* ---- keys: the ones a file browser is expected to answer ---- */

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (pop !== null || upload !== null || pictureShown !== null || backUp !== null) return;
      if (panelOpen || typingIn(event.target)) return;
      if (tools.busy || titleTools.busy) return;
      const command = event.ctrlKey || event.metaKey;
      const key = event.key.toLowerCase();
      if (!command && !event.altKey && key === "i" && oneVideo) {
        event.preventDefault();
        tools.openDetails(titleName, oneVideo);
        return;
      }
      // Space on a button presses that button; anywhere else it opens the picture.
      const onControl = Boolean(
        (event.target as HTMLElement | null)?.closest?.("button, a, summary, [role=button]")
      );
      if (!command && !event.altKey && key === " " && one?.picture && !onControl) {
        event.preventDefault();
        preview(one);
        return;
      }
      if (!command && !event.altKey && key === "t" && trackFiles.length) {
        event.preventDefault();
        editTracks();
        return;
      }
      if (command && key === "v" && clip && !pasteOff) {
        event.preventDefault();
        paste(clip.mode === "cut" ? "move" : "copy");
        return;
      }
      if (!pickedEntries.length) return;
      // Copying words off the page still works when words are what is selected.
      const marked = window.getSelection()?.toString();
      if (command && key === "x") {
        event.preventDefault();
        cut(pickedEntries);
      } else if (command && key === "c" && !marked) {
        event.preventDefault();
        copy(pickedEntries);
      } else if (event.key === "Delete") {
        event.preventDefault();
        remove(pickedEntries);
      } else if (event.key === "F2" && one) {
        event.preventDefault();
        rename(one);
      } else if (event.key === "Escape") {
        clearPicks();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  const rootError = root.isError ? errorText(root.error, "Could not read the library.") : null;
  const listError =
    listing.isError && !settled ? errorText(listing.error, "Could not read this folder.") : null;
  const shared: TreeShared = {
    library,
    path,
    cutPaths,
    onOpen: open,
    menuFor: entryMenu,
    contextFor: rowMenu,
    marksFor,
  };

  /** Files dragged in from the desktop go to the upload pop-up, never straight to the disk. */
  const dropFiles = (event: DragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    // Without this the browser would leave the page to open the file.
    event.preventDefault();
    const allowed =
      !uploadOff && !upload && !pop && !backUp && !panelOpen && !tools.busy && !titleTools.busy;
    if (event.type === "dragover") {
      event.dataTransfer.dropEffect = allowed ? "copy" : "none";
      setDraggingFiles(allowed);
      return;
    }
    setDraggingFiles(false);
    if (!allowed) return;
    const files = Array.from(event.dataTransfer.files);
    if (files.length) uploadHere(undefined, files);
  };

  return (
    <div
      className="explore relative flex h-full min-h-0 flex-col"
      data-open={Boolean(path)}
      onDragOver={dropFiles}
      onDragLeave={(event) => {
        if (!(
          event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget)
        ))
          setDraggingFiles(false);
      }}
      onDrop={dropFiles}
    >
      {draggingFiles && !uploadOff && (
        <div className="pointer-events-none absolute inset-2 z-40 flex flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed border-violet-400 bg-background/95 p-5 text-center">
          <IconUpload className="size-8 text-violet-300" aria-hidden />
          <span className="font-display text-lg">Drop files to review</span>
          <span className="text-sm text-foreground-2">{where}</span>
        </div>
      )}
      <ExploreToolbar
        query={query}
        sort={sort}
        onSort={setSort}
        library={library}
        view="local"
        filters={filters}
        active={activeFilter}
        counts={filterCounts}
        onQuery={(value) => {
          if (!path) clearPicks();
          setQuery(value);
        }}
        onFilter={(value) => {
          if (!path && value !== activeFilter) clearPicks();
          setFilter(value);
        }}
        refreshing={listing.isFetching || root.isFetching}
        onRefresh={() => queryClient.invalidateQueries({ queryKey: ["local-files"] })}
        status={
          info?.free_bytes != null && (
            <span
              title={`${sizeText(info.free_bytes)} free of ${sizeText(info.total_bytes)} on this library's disk`}
            >
              {sizeText(info.free_bytes)} free
            </span>
          )
        }
      />
      {rehearsal && (
        <div
          role="status"
          className="hidden flex-none items-center gap-2 border-b border-amber-500/30 bg-amber-500/8 px-4 py-2 text-[0.8125rem] text-amber-50/90 lg:flex"
        >
          <IconFlask className="size-4 flex-none text-amber-300" aria-hidden />
          Test mode is on. Changes are rehearsed. No files are touched.
        </div>
      )}

      {activeFilter === "titles" && withTitles && (
        <TitlesLibraryStrip
          files={titleTools.readyTotals.files}
          series={titleTools.readyTotals.series}
          progress={titleTools.progress}
          checking={titleTools.checking}
          onRenameAll={titleTools.reviewAll}
          onCheck={() => titleTools.checkTitlesOf()}
        />
      )}

      {running && (
        <div
          role="status"
          className="flex flex-none flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-border bg-well px-4 py-2 text-[0.8125rem] text-foreground-2"
        >
          <IconLoader2 className="size-4 flex-none animate-spin text-brand-hover" aria-hidden />
          <span className="min-w-0 flex-1">
            {running.title} is running. One change runs at a time.
          </span>
          <Button
            size="sm"
            variant="outline"
            className="h-6 flex-none px-2 text-[0.8125rem]"
            onClick={() => setPop({ kind: "job", jobId: running.job_id })}
          >
            See it
          </Button>
        </div>
      )}

      {/* ---- panes: three side by side, one at a time on a narrow screen ---- */}
      <div className="ex-work flex min-h-0 flex-1">
        <LocalTree
          className={cn(path && "hidden lg:flex")}
          rootControls={
            !path && (
              <>
                <Checkbox
                  disabled={!pickable.length}
                  checked={allOn}
                  indeterminate={someOn}
                  onCheckedChange={toggleAll}
                  aria-label="Select everything here"
                />
                <LocalDiskInfo info={info} remote={facts?.remote} />
                <Button
                  variant="outline"
                  size="sm"
                  aria-label="New folder"
                  className="ex-root-add"
                  disabled={!settled || busyHere}
                  onClick={newFolder}
                >
                  <IconFolderPlus />
                  <span>New folder</span>
                </Button>
              </>
            )
          }
          picked={picked}
          onPick={toggle}
          flat={flat}
          titles={titles}
          total={allTitles.length}
          loading={root.isLoading}
          emptyMessage={
            rootError ??
            (query || activeFilter !== "all" ? (
              <>
                {query ? `Nothing here matches “${query}”.` : "No titles match this filter."}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setFilter("all");
                    setQuery("");
                  }}
                >
                  Clear filters
                </Button>
              </>
            ) : (
              "This library is empty."
            ))
          }
          expanded={expanded}
          onToggle={(name) =>
            setExpanded((now) => {
              const next = new Set(now);
              if (next.has(name)) next.delete(name);
              else next.add(name);
              return next;
            })
          }
          onCollapseAll={() =>
            setExpanded((now) =>
              now.size
                ? new Set()
                : new Set(titles.filter((e) => e.kind === "folder").map((e) => e.name))
            )
          }
          // With a folder open the titles are only the way around; the folder
          // on screen is the table, and that is where its menu is.
          menu={path ? undefined : folderMenu}
          shared={shared}
        />

        {path && (
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            <div className="ex-path">
              <div className="ex-path-crumb flex min-w-0 items-center gap-2">
                {path && (
                  <button
                    type="button"
                    aria-label="Up one folder"
                    onClick={() => open(parentOf(path))}
                    className="ex-back"
                  >
                    <IconArrowLeft className="size-4" />
                  </button>
                )}
                <nav
                  aria-label="Where you are"
                  className="flex min-w-0 items-center gap-1 text-foreground-2"
                >
                  <button
                    type="button"
                    onClick={() => open("")}
                    className={cn(
                      "ex-crumb-root flex-none hover:text-foreground hover:underline",
                      !path && "font-medium text-foreground"
                    )}
                  >
                    {label}
                  </button>
                  {crumbs.map((name, index) => {
                    const last = index === crumbs.length - 1;
                    return (
                      <span
                        key={`${index}:${name}`}
                        className="ex-crumb flex flex-none items-center gap-[5px]"
                        data-here={last || undefined}
                        title={name}
                      >
                        <IconChevronRight className="size-3 flex-none opacity-50" />
                        {last ? (
                          <span className="font-medium text-foreground">{name}</span>
                        ) : (
                          <button
                            type="button"
                            onClick={() => open(crumbs.slice(0, index + 1).join("/"))}
                            className="hover:text-foreground hover:underline"
                          >
                            {name}
                          </button>
                        )}
                      </span>
                    );
                  })}
                </nav>
              </div>

              <span className="ex-path-count flex-none font-mono text-[0.8125rem] text-foreground-3 sm:ml-auto xl:hidden 2xl:inline">
                {settled ? `${count(entries.length, "item")} · ${sizeText(fileBytes)}` : ""}
              </span>

              <div className="ex-path-pinned flex flex-none items-center gap-1.5">
                <Button
                  size="sm"
                  variant="outline"
                  aria-label="New folder"
                  className="ex-new-folder h-6 flex-none px-2 text-[0.8125rem]"
                  disabled={!settled || busyHere}
                  title={busyHere ? BUSY_LOCK : `Make a folder in ${where}`}
                  onClick={newFolder}
                >
                  <IconFolderPlus className="mr-1 size-3.5" />
                  <span>New folder</span>
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  aria-label="Upload files"
                  className="ex-upload shrink-0 gap-1.5 px-2"
                  disabled={Boolean(uploadOff)}
                  title={uploadOff || "Upload files"}
                  onClick={() => uploadHere()}
                >
                  <IconUpload className="size-4" aria-hidden />
                  <span>Upload</span>
                </Button>
                {/* Also the way to a file that is no longer here: a deleted
                    episode has no row to carry a marker, only this count. */}
                {keptTitle && keptTotal > 0 && (
                  <Button
                    size="sm"
                    variant="outline"
                    aria-label={`Backups (${keptTotal})`}
                    className="ex-backups h-6 flex-none gap-1 px-2 text-[0.8125rem]"
                    title={`${keptTotal} backup version${keptTotal === 1 ? "" : "s"} in ${keptTitle}`}
                    onClick={() =>
                      setKeptScope({
                        mediaType: library,
                        folder: keptTitle,
                        key: null,
                        label: keptTitle,
                      })
                    }
                  >
                    <IconHistory className="size-3.5" />
                    <span className="ex-backups-word">Backups</span>
                    <span className="font-mono tabular-nums">{keptTotal}</span>
                  </Button>
                )}
              </div>

              <div className="ex-path-secondary flex items-center gap-1.5">
                <Button
                  size="sm"
                  variant="outline"
                  aria-label="Search this folder"
                  aria-pressed={finding}
                  title="Search this folder"
                  className="ex-find-toggle ml-auto h-6 flex-none px-2 sm:ml-0 lg:hidden"
                  onClick={() => setFind(finding ? null : { at: path, text: "" })}
                >
                  <IconSearch className="size-4" />
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  className="h-6 flex-none px-2 text-[0.8125rem] 2xl:hidden"
                  onClick={() => setPanelOpen(true)}
                >
                  Actions
                </Button>
                {hasFiles && <ViewModes view={view} onChange={setView} />}
              </div>
            </div>

            {finding && (
              <label className="ex-find">
                <IconSearch aria-hidden />
                <input
                  type="search"
                  autoFocus
                  aria-label="Search this folder"
                  placeholder="Search this folder"
                  value={find?.text ?? ""}
                  onChange={(event) => {
                    clearPicks();
                    setLimit(PAGE);
                    setFind({ at: path, text: event.target.value });
                  }}
                />
                {needle && (
                  <span>
                    {listed.length} of {entries.length}
                  </span>
                )}
              </label>
            )}

            {busyHere && (
              <div
                role="status"
                className="flex-none border-b border-amber-500/30 bg-amber-500/8 px-4 py-2 text-[0.8125rem] text-amber-50/90"
              >
                {BUSY_LOCK}
              </div>
            )}

            {listError ? (
              <div className="flex min-h-0 flex-1 flex-col items-center gap-3 px-4 py-14 text-center">
                <p className="text-sm text-muted-foreground">{listError}</p>
                {path && (
                  <Button size="sm" variant="outline" onClick={() => open("")}>
                    Back to {label}
                  </Button>
                )}
              </div>
            ) : (
              <TableShell
                key={path}
                menu={folderMenu}
                notices={
                  <>
                    {" "}
                    {path && (
                      <NestedBanner
                        count={nestedHere}
                        scope={flat ? "movie" : seasonFolder ? "season" : "series"}
                        onRepair={() => tools.openRepair(titleName, seasonFolder)}
                      />
                    )}
                    {path && withTitles && (
                      <TitlesBanner
                        tba={tbaHere}
                        status={titleStatus?.[titleName]}
                        season={seasonFolder ?? undefined}
                        scope={seasonFolder ? "season" : "series"}
                        refreshing={titleTools.refreshing}
                        checking={titleTools.checking}
                        onRename={() => titleTools.review(titleName, seasonFolder)}
                        onRefresh={() => titleTools.refreshTitlesOf(titleName)}
                        onCheck={() => titleTools.checkTitlesOf(titleName)}
                        onFindOnTmdb={() => titleTools.findOnTmdb(titleName)}
                      />
                    )}
                  </>
                }
                loading={!settled}
                empty={
                  !settled
                    ? null
                    : entries.length === 0
                      ? "This folder is empty."
                      : listed.length === 0
                        ? `Nothing in this folder matches “${find?.text.trim()}”.`
                        : null
                }
              >
                <table
                  className={cn(
                    "ex-local-table w-full table-fixed border-collapse",
                    compare && "ex-local-compare"
                  )}
                >
                  <thead>
                    <tr>
                      <Th className={SELECT_COL}>
                        <Checkbox
                          checked={allOn}
                          indeterminate={someOn}
                          onCheckedChange={toggleAll}
                          aria-label="Select everything here"
                        />
                      </Th>
                      <Th className={NAME_COL}>
                        Name
                        {unknownCopies && (
                          <span className="ml-3 text-foreground-2">? = remote status unknown</span>
                        )}
                      </Th>
                      <Th className="w-[106px]">Size</Th>
                      <Th className="hidden w-[104px] md:table-cell">Changed</Th>
                      {compare && <Th className="w-[76px]">Copies</Th>}
                      <Th className={MENU_COL} />
                    </tr>
                  </thead>
                  <tbody>
                    {shown.map((entry) => {
                      const locked = lockOf(entry);
                      const busy = entry.busy || busyHere;
                      const isPicked = picked.has(entry.path) && !locked;
                      const folder = entry.kind === "folder";
                      const isCut = cutPaths.has(entry.path);
                      const keptKey =
                        keptTitle && entry.kind === "file" && entry.video
                          ? keptKeyForFile(library, keptEpisodes, entry.episodes)
                          : null;
                      const keptCount = keptKey ? (keptEpisodes?.[keptKey]?.versions ?? 0) : 0;
                      return (
                        <Row
                          key={entry.path}
                          view="list"
                          selected={isPicked}
                          muted={isCut}
                          menu={() => rowMenu(entry, busy)}
                          onClick={
                            folder
                              ? () => open(entry.path)
                              : locked && !entry.picture
                                ? undefined
                                : (event) => {
                                    // A second click in a row opens a picture, and
                                    // leaves the selection as it was before the first.
                                    if (!locked) toggle(entry);
                                    if (entry.picture && event.detail === 2) preview(entry);
                                  }
                          }
                        >
                          {locked ? (
                            <Td className={SELECT_COL} />
                          ) : (
                            <TickCell
                              checked={isPicked}
                              label={`Select ${entry.name}`}
                              onToggle={() => toggle(entry)}
                            />
                          )}
                          <Td className={cn(NAME_COL, NAME_CELL)}>
                            <div className="ex-file">
                              {entry.kind !== "file" && (
                                <EntryIcon entry={entry} active={isPicked} />
                              )}
                              {entry.picture && (
                                <button
                                  type="button"
                                  className="ex-preview"
                                  title="Preview picture"
                                  aria-label={`Preview ${entry.name}`}
                                  onClick={(event) => {
                                    event.stopPropagation();
                                    preview(entry);
                                  }}
                                >
                                  <IconPhoto aria-hidden />
                                </button>
                              )}
                              <span className="min-w-0 font-medium break-words text-foreground">
                                {entry.name}
                              </span>
                              <EntryTags
                                entry={entry}
                                busy={entry.busy}
                                cut={isCut}
                                marks={marksFor(entry)}
                              />
                              {keptKey && keptTitle && (
                                <KeptMarker
                                  count={keptCount}
                                  what={entry.name}
                                  onOpen={() =>
                                    setKeptScope({
                                      mediaType: library,
                                      folder: keptTitle,
                                      key: keptKey,
                                      label:
                                        keptKey === "movie"
                                          ? keptTitle
                                          : `${keptTitle} · ${keptKey}`,
                                    })
                                  }
                                />
                              )}
                            </div>
                          </Td>
                          <Td className="font-mono text-[0.8125rem] text-foreground-3">
                            {inside(entry)}
                          </Td>
                          <Td className="hidden text-[0.8125rem] text-foreground-3 md:table-cell">
                            <span title={dateTime(entry.modified) || undefined}>
                              {changed(entry)}
                            </span>
                          </Td>
                          {compare && (
                            <Td className="ex-locations">
                              {entry.kind === "file" && (
                                <CopyLocations local remote={remoteFor(entry)} />
                              )}
                            </Td>
                          )}
                          <Td className={MENU_COL}>
                            <EntryMenu name={entry.name} spec={entryMenu(entry, busy)} />
                          </Td>
                        </Row>
                      );
                    })}
                  </tbody>
                </table>
                {listed.length > shown.length && (
                  <div className="flex justify-center p-3">
                    <Button size="sm" variant="outline" onClick={() => setLimit(limit + PAGE)}>
                      Show {Math.min(PAGE, listed.length - shown.length)} more of {listed.length}
                    </Button>
                  </div>
                )}
              </TableShell>
            )}
          </div>
        )}

        {(path || pickedEntries.length > 0 || clip) && (
          <aside className="ex-actions hidden flex-none flex-col border-l border-border bg-sidebar 2xl:flex">
            {panel}
          </aside>
        )}
      </div>

      <span className="sr-only" role="status">
        {clip ? clipWords(clip) : ""}
      </span>
      {/* ---- what is picked or on the clipboard, where the panel is off screen ---- */}
      {(pickedEntries.length > 0 || clip) && (
        <div className="ex-picks flex flex-col items-center justify-center gap-1 2xl:hidden">
          {clip && !pickedEntries.length && pasteOff && (
            <span className="text-center text-[0.8125rem] text-foreground-2">{pasteOff}</span>
          )}
          <div className="pointer-events-auto flex max-w-full items-center gap-2 rounded-full border border-border bg-elevated/95 py-1.5 pr-1.5 pl-3.5 shadow-[0_18px_40px_-16px_rgba(0,0,0,0.85)] backdrop-blur">
            {pickedEntries.length > 0 ? (
              <>
                <span className="min-w-0 truncate text-[0.8125rem] font-medium text-foreground">
                  {pickedEntries.length} picked
                  {pickedFolders === 0 && (
                    <span className="ml-1.5 font-mono text-[0.8125rem] text-foreground-3">
                      {sizeText(pickedBytes)}
                    </span>
                  )}
                </span>
                <Button
                  size="sm"
                  className="h-7 flex-none rounded-full px-3"
                  onClick={() => cut(pickedEntries)}
                >
                  <IconScissors className="mr-1.5 size-3.5" />
                  Cut
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 flex-none rounded-full px-3"
                  onClick={() => copy(pickedEntries)}
                >
                  <IconCopy className="mr-1.5 size-3.5" />
                  Copy
                </Button>
              </>
            ) : clip ? (
              <>
                <span className="min-w-0 truncate text-[0.8125rem] font-medium text-foreground">
                  {clipWords(clip)}
                </span>
                <Button
                  size="sm"
                  className="h-7 flex-none rounded-full px-3"
                  disabled={Boolean(pasteOff)}
                  title={pasteOff || `Paste into ${where}`}
                  onClick={() => paste(clip.mode === "cut" ? "move" : "copy")}
                >
                  <IconClipboard className="mr-1.5 size-3.5" />
                  Paste here
                </Button>
              </>
            ) : null}
            <button
              type="button"
              aria-label="More actions"
              onClick={() => setPanelOpen(true)}
              className="grid size-7 flex-none place-items-center rounded-full text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              <IconDots className="size-4" />
            </button>
            <button
              type="button"
              aria-label={
                pickedEntries.length ? "Clear selection" : "Forget what was cut or copied"
              }
              onClick={pickedEntries.length ? clearPicks : clearClip}
              className="grid size-7 flex-none place-items-center rounded-full text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              <IconX className="size-4" />
            </button>
          </div>
        </div>
      )}

      {/* ---- status bar ---- */}
      <div className="ex-footer flex h-8 flex-none items-center gap-3 border-t border-border bg-well px-3.5 font-mono text-[0.8125rem] text-foreground-3 md:rounded-b-xl">
        <span className={cn("min-w-0 flex-1", SCROLL_X)}>{where}</span>
        <span className="hidden flex-none items-center gap-2.5 lg:flex">
          <Hint keys={["ctrl", "X"]} label="cut" />
          <Hint keys={["ctrl", "C"]} label="copy" />
          <Hint keys={["ctrl", "V"]} label="paste" />
          <Hint keys={["F2"]} label="rename" />
          <Hint keys={["del"]} label="delete" />
          <Hint keys={["i"]} label="inside" />
          <Hint keys={["t"]} label="tracks" />
          <Hint keys={["space"]} label="preview" />
        </span>
      </div>

      <ActionsDialog title="File actions" open={panelOpen} onOpenChange={setPanelOpen}>
        {panel}
      </ActionsDialog>

      <FilesPop pop={pop} onChange={closePop} onStarted={started} />
      <UploadPop target={upload} onClose={closeUpload} />
      <PicturePop
        target={pictureShown === null ? null : { library, path: pictureShown, pictures }}
        onMove={(next) => setPicture({ at: path, path: next })}
        onClose={() => setPicture(null)}
      />
      {tools.dialogs}
      {titleTools.dialogs}
      <BackUpPop
        scope={backUp}
        onClose={() => setBackUp(null)}
        onSeeKept={
          keptTitle
            ? () => {
                setBackUp(null);
                setKeptScope({
                  mediaType: library,
                  folder: keptTitle,
                  key: null,
                  label: keptTitle,
                });
              }
            : undefined
        }
      />
      <KeptVersionsPop scope={keptScope} onClose={() => setKeptScope(null)} />
    </div>
  );
}
