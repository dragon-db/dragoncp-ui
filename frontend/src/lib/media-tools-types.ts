/** The media tools on each server, as `/api/media-tools` describes them. */

export type MediaToolsSide = "local" | "remote";

export type MediaToolsState = "not_checked" | "ready" | "limited" | "not_ready" | "unavailable";

export interface MediaTool {
  name: string;
  family: string;
  role: "read" | "write" | "helper";
  purpose: string;
  required: boolean;
  install: string;
  found: boolean;
  path: string | null;
  version: string | null;
  version_text: string | null;
  state: "ok" | "missing" | "broken";
  error: string | null;
  /** Found outside DragonCP's own PATH, or a snap's limits. */
  note: string | null;
}

export interface MediaTrack {
  index: number | null;
  type: "video" | "audio" | "subtitles" | "other";
  /** The tool's own name for the format. */
  codec: string | null;
  /** The short name a person knows it by: HEVC, DD+, SRT. */
  format: string | null;
  /** As the file states it: `eng`, `en`, `und`. */
  language: string | null;
  /** mkvmerge only: the fuller tag, e.g. `es-419`, `pt-BR`. */
  language_ietf: string | null;
  name: string | null;
  default: boolean | null;
  forced: boolean | null;
  /** SDH: subtitles that also describe sounds. */
  hearing_impaired: boolean | null;
  /** Audio description for viewers who cannot see the picture. */
  visual_impaired: boolean | null;
  commentary: boolean | null;
  /** The track is in the title's original language. */
  original: boolean | null;
  channels: number | null;
  width: number | null;
  height: number | null;
  frame_rate: number | null;
  hdr: "HDR10" | "HDR10+" | "HLG" | "Dolby Vision" | null;
  /** Bits a second. */
  bitrate: number | null;
}

/** One file's basic information, the same shape whichever tool read it. */
export interface MediaInfo {
  container: string | null;
  title: string | null;
  duration_seconds: number | null;
  tracks: MediaTrack[];
  counts: { video: number; audio: number; subtitles: number };
  /** None when the tool does not count them (MediaInfo). */
  attachments: number | null;
  /** Fonts among the attachments: what styled subtitles are drawn with. */
  fonts: number | null;
  chapters: number | null;
  errors: string[];
  warnings: string[];
}

export interface MediaRead {
  tool: string;
  tool_version: string | null;
  ok: boolean;
  seconds: number | null;
  error: string | null;
  info: MediaInfo | null;
}

/** One file read on one server: `POST /api/media-tools/probe`. */
export interface MediaProbe extends MediaRead {
  side: MediaToolsSide;
  library: string;
  path: string;
  size: number | null;
}

export interface MediaSample {
  library: string;
  label: string;
  /** Relative to the library folder. */
  file: string | null;
  size: number | null;
  reads: MediaRead[];
  problem: string | null;
  /** Media server only: whether DragonCP could edit this file later. */
  writable?: boolean;
  /** Media server only: above 1, a backup shares this file's data. */
  links?: number;
}

export interface MediaToolsSideStatus {
  side: MediaToolsSide;
  label: string;
  state: MediaToolsState;
  summary: string;
  checked_at: string | null;
  checking: boolean;
  tools: MediaTool[];
  helpers: MediaTool[];
  samples: MediaSample[];
  /** Remote only: whether the browse session is open right now. */
  session?: { connected: boolean; configured: boolean };
  /** Answered from the last check, which was moments ago. */
  throttled?: boolean;
  next_check_at?: string | null;
}

export interface MediaToolsStatus {
  local: MediaToolsSideStatus;
  remote: MediaToolsSideStatus;
}

// ------------------------------------------------------------------ track edits

export type NameMode = "keep" | "clean" | "rewrite" | "clear";
/** The title stored inside the file. Clean clears a release name, keeps a plain name. */
export type TitleMode = "keep" | "clean" | "clear";

export interface ReplaceRule {
  find: string;
  replace: string;
  regex: boolean;
}

/** What to do to the picked files. Sent with every preview and with Apply. */
export interface EditRecipe {
  names: { video: Exclude<NameMode, "rewrite">; audio: NameMode; subtitles: NameMode };
  title: TitleMode;
  /** Rewritten audio names say the channels: "English 5.1". */
  channels: boolean;
  /** Words stripped from names, with the brackets around them. */
  words: string[];
  replace: ReplaceRule[];
  /** Subtitle groups to remove: "French|full", "English|sdh". */
  remove: string[];
}

/** Per-track choices made in the preview, keyed by file path then track key. */
export type EditOverrides = Record<
  string,
  Record<string, { name?: string | null; remove?: boolean }>
>;

export interface EditTrack {
  /** The track's UID as text: stable across edits. */
  key: string;
  id: number;
  type: "video" | "audio" | "subtitles" | "other";
  format: string | null;
  language: string | null;
  language_ietf: string | null;
  /** "English", or null when the track names no language. */
  language_name: string | null;
  channels: number | null;
  default: boolean;
  forced: boolean;
  hearing_impaired: boolean;
  old_name: string | null;
  new_name: string | null;
  changed: boolean;
  remove: boolean;
  /** Subtitles only: the removal group it falls in. */
  group: string | null;
  overridden: boolean;
}

export interface EditFile {
  path: string;
  name: string;
  size: number | null;
  mtime: number | null;
  links: number | null;
  blocked: string | null;
  /** propedit: names in place; remux: the file is rewritten. */
  action: "none" | "propedit" | "remux";
  /** Why a rewrite: a track is removed, or a backup shares the file's data. */
  why: "remove" | "linked" | null;
  title: { old: string | null; new: string | null; changed: boolean };
  tracks: EditTrack[];
  renames: number;
  removals: number;
  duration_seconds: number | null;
}

export interface SubtitleGroup {
  key: string;
  language: string;
  kind: "full" | "forced" | "signs" | "sdh" | "commentary";
  kind_label: string;
  files: number;
  tracks: number;
  default_tracks: number;
  checked: boolean;
}

export interface WordSuggestion {
  word: string;
  files: number;
  ticked: boolean;
  source: "release group" | "credit" | "saved" | "track names" | "yours";
}

export interface EditPreview {
  library: string;
  library_label: string;
  folder: string;
  recipe: EditRecipe;
  files: EditFile[];
  subtitle_groups: SubtitleGroup[];
  suggestions: WordSuggestion[];
  totals: {
    files: number;
    blocked: number;
    changed_files: number;
    renames: number;
    title_changes: number;
    removals: number;
    propedit_files: number;
    remux_files: number;
    remux_bytes: number;
    remux_seconds: number;
  };
  free_bytes: number | null;
  /** Why Apply cannot run now, for the whole selection. */
  blocker: string | null;
  test_mode: boolean;
  tools: { mkvmerge: string | null; mkvpropedit: string | null };
  /** The newest edit any of these files had, however old. Null when none was edited. */
  last_edit: EditJob | null;
}

export type EditFileStatus = "waiting" | "running" | "done" | "failed" | "skipped" | "rehearsed";

export interface EditJob {
  id: string;
  library: string;
  folder: string;
  kind: "apply" | "undo";
  undo_of: string | null;
  dry_run: boolean;
  status: "running" | "done" | "partial" | "failed";
  started_at: string;
  finished_at: string | null;
  actor: string | null;
  total: number;
  done: number;
  failed: number;
  skipped: number;
  current: { path: string; progress: number } | null;
  summary: string | null;
  undone_by: string | null;
  can_undo: boolean;
  /** What was chosen, for an apply: lets the same edit be made again. */
  recipe: EditRecipe | null;
  files: Array<{
    path: string;
    name: string;
    action: string;
    status: EditFileStatus;
    message: string | null;
  }>;
}
