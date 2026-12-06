import { createFileRoute } from "@tanstack/react-router";
import {
  MEDIA_INDEX_TABS,
  MediaIndexPage,
  type MediaIndexTab,
} from "@/components/pages/media-index";

/**
 * `tab` opens one tab; `title` limits Files to one title (a title's file count
 * links here); `q` starts Files with a search, so another page can link to a
 * file by its name.
 */
export const Route = createFileRoute("/_authenticated/media-index/")({
  validateSearch: (
    search: Record<string, unknown>
  ): { tab?: MediaIndexTab; title?: number; q?: string } => {
    const title = Number(search.title);
    return {
      tab: MEDIA_INDEX_TABS.includes(search.tab as MediaIndexTab)
        ? (search.tab as MediaIndexTab)
        : undefined,
      title: Number.isInteger(title) && title > 0 ? title : undefined,
      q: typeof search.q === "string" && search.q.trim() ? search.q : undefined,
    };
  },
  component: MediaIndexComponent,
});

function MediaIndexComponent() {
  const { tab, title, q } = Route.useSearch();
  return (
    <MediaIndexPage tab={tab ?? (title || q ? "files" : "titles")} titleId={title} query={q} />
  );
}
