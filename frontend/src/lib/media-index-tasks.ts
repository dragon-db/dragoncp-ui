/**
 * The Media index "Needs you" list: one task per thing a person has to look at,
 * built from the last file check and the title scan. Words and small helpers
 * live here so the components stay layout only (and fast refresh keeps working).
 */
import {
  isCheck,
  type CheckFinding,
  type CheckOutcome,
  type FileLibrary,
  type FilesOverview,
  type FixOutcome,
  type IndexResult,
} from "@/lib/media-file-types";
import { LIBRARY_LABEL, LIBRARY_ORDER, plural } from "@/lib/media-index-format";
import type { SplitShow, TitlesOverview } from "@/lib/media-title-types";

export interface FileTask {
  kind: CheckFinding;
  /** "moved:tvshows": one kind of difference in one library, which one Record covers. */
  key: string;
  library: FileLibrary;
  count: number;
  check: CheckOutcome;
}

export interface SplitTask {
  kind: "split";
  key: "split";
  splits: SplitShow[];
  count: number;
}

export interface PickTask {
  kind: "pick";
  key: "pick";
  count: number;
}

export type IndexTask = FileTask | SplitTask | PickTask;

export const FINDING_ORDER: CheckFinding[] = ["moved", "new", "missing", "changed"];

export function isFileTask(task: IndexTask): task is FileTask {
  return task.kind !== "split" && task.kind !== "pick";
}

/** The check the page shows: the run that just finished, else the last one kept over a restart. */
export function checkResult(files: FilesOverview | undefined): IndexResult | null {
  if (!files) return null;
  const status = files.index;
  return (status.finished_at ? status.result : files.last_run?.result) ?? null;
}

/** Files first (that is where the work usually is), then folders. */
export function buildTasks(
  files: FilesOverview | undefined,
  titles: TitlesOverview | undefined
): IndexTask[] {
  const tasks: IndexTask[] = [];
  const result = checkResult(files);
  if (result) {
    for (const finding of FINDING_ORDER) {
      for (const library of LIBRARY_ORDER) {
        const outcome = result.libraries[library];
        if (isCheck(outcome) && outcome[finding] > 0) {
          tasks.push({
            kind: finding,
            key: `${finding}:${library}`,
            library,
            count: outcome[finding],
            check: outcome,
          });
        }
      }
    }
  }
  const splits = titles?.splits ?? [];
  if (splits.length) tasks.push({ kind: "split", key: "split", splits, count: splits.length });
  const pick = titles?.summary.tmdb.needs_pick ?? 0;
  if (pick > 0) tasks.push({ kind: "pick", key: "pick", count: pick });
  return tasks;
}

/** The one task whose button is violet: the first with a real action. */
export function leadKey(tasks: IndexTask[]): string | null {
  return tasks.find((task) => ["moved", "new", "changed", "pick"].includes(task.kind))?.key ?? null;
}

/** A run of words, some of them bold. */
export type Words = (string | { strong: string })[];

export interface TaskWords {
  title: string;
  /** For "Next: …". */
  short: string;
  why: Words;
}

export function taskWords(task: IndexTask): TaskWords {
  const n = task.count;
  switch (task.kind) {
    case "moved":
      return {
        title: `${plural(n, "file was", "files were")} moved outside DragonCP`,
        short: `${plural(n, "file")} moved`,
        why: [
          "They play fine. DragonCP's list still has their old folder, so record the move to keep each file's history with it.",
        ],
      };
    case "new":
      return {
        title: `${plural(n, "new file")} on the media server`,
        short: plural(n, "new file"),
        why: ["They were put there outside DragonCP. Add them so they get a history."],
      };
    case "missing":
      return {
        title: `${plural(n, "file is", "files are")} gone from the media server`,
        short: `${plural(n, "file")} gone`,
        why: [
          "Deleted outside DragonCP, or its disk isn't mounted. Check the disk before you mark it removed.",
        ],
      };
    case "changed":
      return {
        title: `${plural(n, "file has", "files have")} changed outside DragonCP`,
        short: `${plural(n, "file")} changed`,
        why: [
          "Same name, but a different size or date. Record the change so each file's history shows it.",
        ],
      };
    case "split": {
      const name = task.splits[0]?.tmdb.name;
      if (n === 1) {
        return {
          title: "One show is in two folders",
          short: "In two folders",
          why: name
            ? [
                "Both folders match ",
                { strong: name },
                " on TMDB, but Sonarr and syncs only use one of them.",
              ]
            : ["Both folders match one TMDB title, but Sonarr and syncs only use one of them."],
        };
      }
      return {
        title: `${n.toLocaleString()} shows are each in more than one folder`,
        short: "In two folders",
        why: [
          "Each one's folders match one TMDB title, but Sonarr and syncs only use one folder of each.",
        ],
      };
    }
    case "pick":
      return {
        title: `${plural(n, "title needs", "titles need")} a TMDB match picked`,
        short: "Pick a match",
        why: [
          "TMDB found more than one possible match for these folders. Choose the right one for each.",
        ],
      };
  }
}

/** A ticket's tag, in the same words as the pop-up's rows. */
export const VERB: Record<IndexTask["kind"], { label: string; tone: "warn" | "ok" | "bad" }> = {
  moved: { label: "Moved", tone: "warn" },
  new: { label: "New", tone: "ok" },
  missing: { label: "Gone", tone: "bad" },
  changed: { label: "Changed", tone: "warn" },
  split: { label: "Same show", tone: "warn" },
  pick: { label: "Pick one", tone: "warn" },
};

export function ticketButton(task: IndexTask): string {
  const one = task.count === 1;
  switch (task.kind) {
    case "moved":
      return "See what moved";
    case "new":
      return one ? "See the new file" : "See the new files";
    case "missing":
      return one ? "See the missing file" : "See the missing files";
    case "changed":
      return one ? "See the changed file" : "See the changed files";
    case "split":
      return one ? "See both folders" : "See the folders";
    case "pick":
      return `See the ${plural(task.count, "folder")}`;
  }
}

/** What Record (or Add, or Mark removed) says once it is done. */
export function doneWords(fixed: FixOutcome): { title: string; why: string } {
  const n = fixed.done;
  switch (fixed.finding) {
    case "moved":
      return {
        title: `Recorded ${plural(n, "moved file")}`,
        why: "Each file's history now shows its new folder. Nothing else to do here.",
      };
    case "new":
      return {
        title: `Added ${plural(n, "file")}`,
        why: "Each one now has a history, starting today.",
      };
    case "missing":
      return {
        title: `Marked ${plural(n, "file")} removed`,
        why:
          n === 1
            ? "Its history stays. If the file comes back, it picks up where it left off."
            : "Their history stays. If a file comes back, it picks up where it left off.",
      };
    case "changed":
      return {
        title: `Recorded ${plural(n, "changed file")}`,
        why: "Each file's history now has a line for the change.",
      };
  }
}

/** The action a file task's pop-up ends with, its question, and what it promises. */
export const FINDING_ACTION: Record<
  CheckFinding,
  { button: (n: number) => string; note: string; ask: string; yes: (n: number) => string }
> = {
  moved: {
    button: (n) => `Record ${plural(n, "move")}`,
    note: "Changes DragonCP's list only. No file on disk is touched.",
    ask: "DragonCP checks the disks again first. If anything changed since the check, it records nothing and shows the new list.",
    yes: (n) => `Yes, record ${plural(n, "move")}`,
  },
  new: {
    button: (n) => `Add ${plural(n, "file")}`,
    note: "Nothing on disk changes.",
    ask: "DragonCP reads each file once to record it (about 2 MB each). Nothing on disk changes.",
    yes: (n) => `Yes, add ${plural(n, "file")}`,
  },
  missing: {
    button: (n) => `Mark ${plural(n, "file")} removed`,
    note: "Check the disk first.",
    ask: "Only do this if the files are really gone, not on a disk that is not mounted. Their history stays, and a file that comes back picks up where it left off.",
    yes: (n) => `Yes, mark ${plural(n, "file")} removed`,
  },
  changed: {
    button: (n) => `Record ${plural(n, "change")}`,
    note: "DragonCP reads each file again. Nothing on disk changes.",
    ask: "DragonCP checks the disks again first, then reads each file once more (about 2 MB each) for its new size and fingerprint.",
    yes: (n) => `Yes, record ${plural(n, "change")}`,
  },
};

/* ------------------------------------------------------------------ paths */

/** The paths a file task lists (up to 50 of each kind); for moves, where they are now. */
export function taskPaths(task: FileTask): string[] {
  return task.kind === "moved"
    ? task.check.examples.moved.map((move) => move.to)
    : task.check.examples[task.kind];
}

export function examplesShown(task: FileTask): number {
  return task.kind === "moved"
    ? task.check.examples.moved.length
    : task.check.examples[task.kind].length;
}

/** The show or film folder every listed path is in, when they share one. */
export function topFolder(paths: string[]): string | null {
  const tops = new Set(paths.map((path) => path.split("/")[0]));
  return tops.size === 1 ? [...tops][0] || null : null;
}

/** The deepest folder every path shares: "Example Show (2020)/Season 01". */
export function commonFolder(paths: string[]): string {
  if (!paths.length) return "";
  let parts = paths[0].split("/").slice(0, -1);
  for (const path of paths.slice(1)) {
    const other = path.split("/").slice(0, -1);
    let k = 0;
    while (k < parts.length && k < other.length && parts[k] === other[k]) k++;
    parts = parts.slice(0, k);
  }
  return parts.join("/");
}

export function fileNameOf(path: string): string {
  return path.split("/").pop() ?? path;
}

export interface MoveItem {
  from: string;
  to: string;
  /** The part of the path below the renamed folder. */
  rest: string;
}

export interface MoveGroup {
  /** "folder": a folder renamed, file names the same. "name"/"both": a file's own name changed. */
  kind: "folder" | "name" | "both";
  from: string;
  to: string;
  items: MoveItem[];
}

/**
 * A folder renamed by hand is one line, not N near-identical paths. Only a
 * file whose own name changed shows its old and new name.
 */
export function groupMoves(moves: { from: string; to: string }[]): MoveGroup[] {
  const groups = new Map<string, MoveGroup>();
  for (const move of moves) {
    const a = move.from.split("/");
    const b = move.to.split("/");
    let k = 0;
    while (k < Math.min(a.length, b.length) && a[a.length - 1 - k] === b[b.length - 1 - k]) k++;
    let kind: MoveGroup["kind"] = "folder";
    let from = a.slice(0, a.length - k).join("/");
    let to = b.slice(0, b.length - k).join("/");
    if (k === 0) {
      from = a.slice(0, -1).join("/");
      to = b.slice(0, -1).join("/");
      kind = from === to ? "name" : "both";
    }
    const key = `${kind}|${from}|${to}`;
    let group = groups.get(key);
    if (!group) {
      group = { kind, from, to, items: [] };
      groups.set(key, group);
    }
    group.items.push({ ...move, rest: a.slice(a.length - k).join("/") });
  }
  return [...groups.values()];
}

export interface Mark {
  text: string;
  mark: "same" | "del" | "ins";
}

/** Old and new text with only the changed whole words marked: "720p" to "1080p", never "72". */
export function marked(before: string, after: string): [Mark[], Mark[]] {
  let p = 0;
  while (p < before.length && p < after.length && before[p] === after[p]) p++;
  let s = 0;
  while (
    s < before.length - p &&
    s < after.length - p &&
    before[before.length - 1 - s] === after[after.length - 1 - s]
  )
    s++;
  const word = (c: string | undefined) => /[\p{L}\p{N}]/u.test(c ?? "");
  while (p > 0 && word(before[p - 1])) p--;
  while (s > 0 && word(before[before.length - s])) s--;
  const parts = (text: string, mark: "del" | "ins"): Mark[] =>
    [
      { text: text.slice(0, p), mark: "same" as const },
      { text: text.slice(p, text.length - s), mark },
      { text: text.slice(text.length - s), mark: "same" as const },
    ].filter((part) => part.text);
  return [parts(before, "del"), parts(after, "ins")];
}

/** "all in Season 01", or "3 in Season 01, 2 in Season 02". */
export function seasonsSentence(items: MoveItem[]): string {
  const counts = new Map<string, number>();
  for (const item of items) {
    const season =
      (item.rest || item.to).split("/").find((part) => /^Season \d+/i.test(part)) ??
      "no season folder";
    counts.set(season, (counts.get(season) ?? 0) + 1);
  }
  const keys = [...counts.keys()];
  return keys.length === 1
    ? `all in ${keys[0]}`
    : keys.map((key) => `${counts.get(key)} in ${key}`).join(", ");
}

export function libraryWord(library: FileLibrary): string {
  return LIBRARY_LABEL[library];
}
