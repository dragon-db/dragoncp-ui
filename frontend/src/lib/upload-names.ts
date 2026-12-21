/**
 * Naming a subtitle or audio file after the video it belongs to.
 *
 * Jellyfin attaches a loose subtitle or audio file to a video only when the
 * file's name starts with the video's name. What follows, between dots, is
 * read as a language and a few marks:
 *
 *   Example Show - S01E01 - Pilot.mkv
 *   Example Show - S01E01 - Pilot.en.srt
 *   Example Show - S01E01 - Pilot.hin.forced.srt
 *   Example Show - S01E01 - Pilot.en.sdh.srt
 *
 * `hi` is one of Jellyfin's marks for "hard of hearing", so Hindi is `hin`.
 */

export interface NameTags {
  /** A language code as Jellyfin reads it: `en`, `hin`, `pt-BR`. '' for none. */
  lang: string;
  /** Only the lines that translate foreign speech. */
  forced: boolean;
  /** Written for the hard of hearing. */
  sdh: boolean;
}

const FORCED = new Set(["forced", "foreign"]);
const SDH = new Set(["sdh", "cc", "hi"]);
const DEFAULT = "default";

/** Three-letter codes the older standard uses, which the newer lists leave out. */
const OLDER_CODES = new Set([
  "alb",
  "arm",
  "baq",
  "bur",
  "chi",
  "cze",
  "dut",
  "fre",
  "geo",
  "ger",
  "gre",
  "ice",
  "mac",
  "may",
  "per",
  "rum",
  "slo",
  "tib",
  "wel",
]);

const CODE = /^[a-z]{2,3}(-[a-z0-9]{2,8})*$/i;

let languageNames: Intl.DisplayNames | null | undefined;

function names(): Intl.DisplayNames | null {
  if (languageNames === undefined) {
    try {
      languageNames = new Intl.DisplayNames(["en"], { type: "language", fallback: "none" });
    } catch {
      languageNames = null;
    }
  }
  return languageNames;
}

/** "Hindi" for `hin`. '' when the code is not a language anyone knows. */
export function languageName(code: string): string {
  const text = code.trim();
  if (!CODE.test(text)) return "";
  const base = text.split("-")[0].toLowerCase();
  if (SDH.has(base) && base !== "cc") return "";
  try {
    return names()?.of(text) ?? (OLDER_CODES.has(base) ? base : "");
  } catch {
    return "";
  }
}

/** What is wrong with a typed language code, or '' when it can be used. */
export function langProblem(text: string): string {
  const code = text.trim();
  if (!code) return "";
  if (code.toLowerCase() === "hi") {
    return "Jellyfin reads “hi” as “hard of hearing”. For Hindi, type hin.";
  }
  if (!CODE.test(code)) return "A language code looks like en, hin or pt-BR.";
  return "";
}

/** A name without its ending, and the ending with its dot. */
export function splitEnding(name: string): [string, string] {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? [name.slice(0, dot), name.slice(dot)] : [name, ""];
}

/** The language and marks a file's own name already carries, read from its end. */
export function readTags(fileName: string): NameTags {
  const tags: NameTags = { lang: "", forced: false, sdh: false };
  const parts = splitEnding(fileName)[0].split(".");
  // Never the first part: that is the name itself.
  for (let index = parts.length - 1; index > 0 && parts.length - index <= 4; index -= 1) {
    const part = parts[index];
    const low = part.toLowerCase();
    if (FORCED.has(low)) tags.forced = true;
    else if (SDH.has(low)) tags.sdh = true;
    else if (low === DEFAULT) continue;
    else if (!tags.lang && CODE.test(part) && languageName(part)) tags.lang = part;
    else break;
  }
  return tags;
}

/** The name a subtitle or audio file takes to go with `video`. */
export function companionName(video: string, fileName: string, tags: NameTags): string {
  const stem = splitEnding(video)[0];
  const ending = splitEnding(fileName)[1].toLowerCase();
  const lang = langProblem(tags.lang) ? "" : tags.lang.trim();
  return [stem, lang, tags.forced ? "forced" : "", tags.sdh ? "sdh" : ""]
    .filter(Boolean)
    .join(".")
    .concat(ending);
}

/** "s1e2" for a name that says S01E02 or 1x02. null when it names no episode. */
export function episodeMark(name: string): string | null {
  const found =
    /(?:^|[^a-z0-9])s(\d{1,4})[ ._-]?e(\d{1,4})(?!\d)/i.exec(name) ??
    /(?:^|[^a-z0-9])(\d{1,2})x(\d{2,3})(?!\d)/i.exec(name);
  return found ? `s${Number(found[1])}e${Number(found[2])}` : null;
}

/**
 * The video in a folder that a chosen file most likely belongs to: the one
 * whose name it already starts with, else the one episode with the same
 * number, else the only video there is. null when that is a guess.
 */
export function matchVideo(fileName: string, videos: string[]): string | null {
  const low = fileName.toLowerCase();
  const named = videos
    .filter((video) => low.startsWith(`${splitEnding(video)[0].toLowerCase()}.`))
    .sort((a, b) => b.length - a.length);
  if (named.length) return named[0];
  const mark = episodeMark(fileName);
  if (mark) {
    const same = videos.filter((video) => episodeMark(video) === mark);
    if (same.length === 1) return same[0];
    if (same.length > 1) return null;
  }
  return videos.length === 1 ? videos[0] : null;
}

/** Whether Jellyfin would attach a file of this name to one of these videos. */
export function goesWith(name: string, videos: string[]): boolean {
  const low = name.toLowerCase();
  return videos.some((video) => low.startsWith(`${splitEnding(video)[0].toLowerCase()}.`));
}
