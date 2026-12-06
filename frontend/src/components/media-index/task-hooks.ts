import { useTitleAt } from "@/hooks/useMediaTitles";
import { andList, libraryLabel, plural, titleName } from "@/lib/media-index-format";
import { isFileTask, taskPaths, topFolder, type IndexTask } from "@/lib/media-index-tasks";
import type { TitleListItem } from "@/lib/media-title-types";

/**
 * The show or film a file task is about, when every listed file is in one
 * title folder. A folder renamed outside DragonCP still has its old name on
 * the title until the next scan, so a move also tries where the files were.
 */
export function useTaskTitle(task: IndexTask | undefined): TitleListItem | null {
  const file = task && isFileTask(task) ? task : null;
  const now = file ? topFolder(taskPaths(file)) : null;
  const before =
    file?.kind === "moved" ? topFolder(file.check.examples.moved.map((move) => move.from)) : null;
  const atNow = useTitleAt(file?.library ?? null, now);
  const tryBefore = Boolean(file && atNow.isFetched && !atNow.data && before && before !== now);
  const atBefore = useTitleAt(
    tryBefore ? (file?.library ?? null) : null,
    tryBefore ? before : null
  );
  return atNow.data ?? atBefore.data ?? null;
}

/** The line above a task's heading: which show, or where. */
export function taskForLine(
  task: IndexTask,
  title: TitleListItem | null,
  pickTitles: TitleListItem[]
): string {
  if (task.kind === "pick") {
    const libraries = [...new Set(pickTitles.map((t) => libraryLabel(t.media_type)))];
    return libraries.length
      ? `${plural(task.count, "folder")} in ${andList(libraries)}`
      : plural(task.count, "folder");
  }
  if (task.kind === "split") {
    if (task.count === 1) {
      const split = task.splits[0];
      const name = split.tmdb.name ?? split.titles[0]?.folder ?? "One show";
      return `${name}, ${libraryLabel(split.titles[0]?.media_type)}`;
    }
    const libraries = [
      ...new Set(task.splits.map((split) => libraryLabel(split.titles[0]?.media_type))),
    ];
    return `${plural(task.count, "show")} in ${andList(libraries)}`;
  }
  const library = libraryLabel(task.library);
  if (title) return `${titleName(title)}, ${library}`;
  const folder = topFolder(taskPaths(task));
  return folder ? `${folder}, ${library}` : `Several folders in ${library}`;
}
