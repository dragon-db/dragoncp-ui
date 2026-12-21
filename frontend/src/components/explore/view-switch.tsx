import {
  IconArrowsSort,
  IconCloud,
  IconChevronsDown,
  IconChevronsUp,
  IconFilter,
  IconDeviceTv,
  IconLayoutList,
  IconMovie,
  IconRefresh,
  IconSearch,
  IconServer2,
} from "@tabler/icons-react";
import { useNavigate } from "@tanstack/react-router";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import type { ExploreIssue } from "./explore-bits";
import "./explore.css";

export const LIBRARIES = [
  { id: "movies", label: "Movies", Icon: IconMovie },
  { id: "tvshows", label: "TV Shows", Icon: IconDeviceTv },
  { id: "anime", label: "Anime", Icon: IconLayoutList },
] as const;

const VIEWS = [
  {
    id: "remote",
    label: "Remote",
    Icon: IconCloud,
    title: "Compare and sync from the remote server",
  },
  { id: "local", label: "Local", Icon: IconServer2, title: "Manage files on the media server" },
] as const;

type View = (typeof VIEWS)[number]["id"];

export interface ExploreFilter<T extends string> {
  id: T;
  label: string;
  icon?: React.ReactNode;
  title?: string;
  issue?: ExploreIssue;
}

interface ToolbarProps<T extends string> {
  library: string;
  view: View;
  query: string;
  onQuery: (value: string) => void;
  filters: ExploreFilter<T>[];
  counts: Partial<Record<T, number>>;
  active: T;
  onFilter: (id: T) => void;
  sort: "recent" | "name";
  onSort: (value: "recent" | "name") => void;
  refreshing: boolean;
  onRefresh: () => void;
  refreshTitle?: string;
  status: React.ReactNode;
}

/** Navigation stays put when a title opens. Search and filters belong to the title list. */
export function ExploreToolbar<T extends string>({
  library,
  view,
  query,
  onQuery,
  filters,
  counts,
  active,
  onFilter,
  sort,
  onSort,
  refreshing,
  onRefresh,
  refreshTitle,
  status,
}: ToolbarProps<T>) {
  const navigate = useNavigate();
  const go = (type: string, next: View) =>
    navigate({
      to: "/media/$type",
      params: { type },
      search: next === "local" ? { view: "local" } : {},
    });
  const refresh = view === "local" ? "Refresh" : "Re-check sync";
  const search = library === "movies" ? "Search movies" : "Search titles";
  return (
    <header className="ex-header">
      <div className="ex-nav">
        <nav aria-label="Library">
          {LIBRARIES.map(({ id, label, Icon }) => (
            <button
              type="button"
              key={id}
              aria-current={id === library ? "page" : undefined}
              onClick={() => go(id, view)}
            >
              <Icon />
              {label}
            </button>
          ))}
        </nav>
        <select aria-label="Library" value={library} onChange={(e) => go(e.target.value, view)}>
          {LIBRARIES.map(({ id, label }) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
        <div className="ex-switch" role="group" aria-label="Server">
          {VIEWS.map(({ id, label, Icon, title }) => (
            <button
              key={id}
              type="button"
              title={title}
              aria-pressed={id === view}
              onClick={() => {
                if (id !== view) go(library, id);
              }}
            >
              <Icon />
              {label}
            </button>
          ))}
        </div>
      </div>
      <div className="ex-filters">
        <label>
          <IconSearch />
          <input
            type="search"
            aria-label={search}
            placeholder="Search"
            value={query}
            onChange={(e) => onQuery(e.target.value)}
          />
        </label>
        <div role="group" aria-label="Filter titles">
          {filters.map(({ id, label, icon, title, issue }) => (
            <button
              type="button"
              key={id}
              title={icon ? [label, title].filter(Boolean).join(" · ") : title}
              aria-label={icon ? `${label} (${counts[id] ?? 0})` : undefined}
              aria-pressed={id === active}
              onClick={() => onFilter(id)}
            >
              {icon ?? label}
              <span data-issue={counts[id] ? issue : undefined}>{counts[id] ?? 0}</span>
            </button>
          ))}
        </div>
        <div className="ex-filter-menu">
          <IconFilter aria-hidden />
          <select
            data-issue={
              counts[active] ? filters.find((filter) => filter.id === active)?.issue : undefined
            }
            value={active}
            onChange={(e) => onFilter(e.target.value as T)}
            aria-label="Filter titles"
          >
            {filters.map(({ id, label }) => (
              <option key={id} value={id}>
                {label} ({counts[id] ?? 0})
              </option>
            ))}
          </select>
        </div>
        <button
          type="button"
          className="ex-sort"
          title={sort === "recent" ? "Sort by name" : "Sort by most recent"}
          onClick={() => onSort(sort === "recent" ? "name" : "recent")}
        >
          <IconArrowsSort />
          {sort === "recent" ? "Recent" : "A–Z"}
        </button>
      </div>
      <div className="ex-sync">
        <div className="ex-health">{status}</div>
        <button
          className="ex-refresh"
          type="button"
          title={refreshTitle ?? refresh}
          aria-label={refresh}
          disabled={refreshing}
          onClick={onRefresh}
        >
          <IconRefresh className={refreshing ? "animate-spin" : ""} />
          <span>{refresh}</span>
        </button>
      </div>
    </header>
  );
}

export function ExpandAll({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  const label = open ? "Collapse all" : "Expand all";
  return (
    <button
      type="button"
      className="ex-expand-all"
      onClick={onToggle}
      title={label}
      aria-label={label}
    >
      {open ? <IconChevronsUp /> : <IconChevronsDown />}
      <span>{label}</span>
    </button>
  );
}

export function ActionsDialog({
  open,
  onOpenChange,
  title,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="ex-dialog ex-actions flex max-h-[88dvh] flex-col gap-0 overflow-hidden p-0 sm:max-w-lg">
        <DialogTitle className="sr-only">{title}</DialogTitle>
        {children}
      </DialogContent>
    </Dialog>
  );
}
