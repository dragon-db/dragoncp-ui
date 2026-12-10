/** The master media table: every video file on the media server (`/api/media-files`). */

export type FileLibrary = "movies" | "tvshows" | "anime";

export interface FileCounts {
  files: number;
  bytes: number;
  edited: number;
  removed: number;
  full_hashed: number;
  no_title: number;
}

export interface FileSummary extends FileCounts {
  libraries: Partial<Record<FileLibrary, FileCounts>>;
  events: number;
  last_event_at: string | null;
}

/** A library's first fill. */
export interface FillOutcome {
  found: number;
  already: number;
  added: number;
  unreadable: number;
  complete: boolean;
}

/** A filled library's check: stat only, nothing changed. */
export interface CheckOutcome {
  checked: number;
  new: number;
  missing: number;
  changed: number;
  moved: number;
  examples: {
    new: string[];
    missing: string[];
    changed: string[];
    moved: { from: string; to: string }[];
  };
  /**
   * A fingerprint of each kind's whole list, handed back when recording it.
   * Absent on a check saved before 2.3.6 added it: check again first.
   */
  tokens?: Record<CheckFinding, string>;
}

export type LibraryOutcome = FillOutcome | CheckOutcome | { skipped: string };

/** A kind of difference a check lists, which an admin can have recorded. */
export type CheckFinding = "moved" | "new" | "missing" | "changed";

/** What an admin asked to record: one kind, one library, as many as were listed. */
export interface FixJob {
  library: FileLibrary;
  finding: CheckFinding;
  expect: number;
}

/** The request: the job, plus the check's fingerprint of what was listed. */
export interface FixRequest extends FixJob {
  token: string;
}

/** How recording it went. `refused` says why nothing was recorded. */
export interface FixOutcome extends FixJob {
  found: number;
  done: number;
  skipped: number;
  refused: string | null;
}

export interface IndexResult {
  libraries: Partial<Record<FileLibrary, LibraryOutcome>>;
  stopped?: boolean;
  /** Set when the run was recording a check finding (and checked again after). */
  fixed?: FixOutcome;
}

export interface FileIndexStatus {
  running: boolean;
  phase?: "listing" | "reading" | "fixing" | "done" | "failed";
  started_at?: string;
  started_by?: string | null;
  finished_at?: string;
  /** Files listed so far (listing phase). */
  listed?: number;
  done?: number;
  total?: number;
  /** Why the index is waiting, e.g. a sync is copying. */
  paused?: string | null;
  /** Set when this run records a check finding rather than indexing. */
  fix?: FixJob;
  result?: IndexResult;
  error?: string | null;
}

export interface FilesOverview {
  summary: FileSummary;
  index: FileIndexStatus;
  /** Libraries whose first fill is done, and when. */
  filled: Partial<Record<FileLibrary, string>>;
  /** The last run, kept over a restart. */
  last_run: { finished_at: string | null; ok: boolean; result: IndexResult | null } | null;
  /** Libraries whose folder is set and readable. */
  libraries: FileLibrary[];
  /** Test mode: no change to a file is recorded; the index and its check still run. */
  test_mode?: boolean;
}

export function isCheck(outcome: LibraryOutcome | undefined): outcome is CheckOutcome {
  return Boolean(outcome && "checked" in outcome);
}

export function isFill(outcome: LibraryOutcome | undefined): outcome is FillOutcome {
  return Boolean(outcome && "found" in outcome);
}

/**
 * What the Media index file list filters on. `tba`: here, and still named
 * TBA where its episode title goes.
 */
export type FileState = "here" | "changed" | "edited" | "removed" | "tba";

export type FileEventKind =
  | "indexed"
  | "arrived"
  | "replaced"
  | "upgraded"
  | "edited"
  | "undone"
  | "renamed"
  | "removed"
  | "remote_removed"
  | "restored"
  | "fixed";

export interface FileListItem {
  id: number;
  media_type: FileLibrary;
  /** Path inside the library folder. */
  rel_path: string;
  media_title_id: number | null;
  season: number | null;
  episode: number | null;
  episode_last: number | null;
  size: number;
  state: "arrived" | "edited" | "removed";
  quality: string | null;
  arrived_at: string | null;
  arrived_via: string | null;
  last_synced_at: string | null;
  first_seen_at: string | null;
  updated_at: string | null;
  title_folder: string | null;
  /** The title's TMDB poster path, when it has one. */
  title_poster: string | null;
  /** The newest history line. */
  last_kind: FileEventKind | null;
  last_at: string | null;
  last_summary: string | null;
  last_actor: string | null;
  event_count: number;
}

/** One page of `GET /media-files/list`. `counts` ignore the state filter. */
export interface FileList {
  files: FileListItem[];
  total: number;
  counts: Record<"all" | FileState, number>;
  limit: number;
  offset: number;
}

export interface FileListParams {
  q?: string;
  library?: FileLibrary;
  state?: FileState;
  title?: number;
  limit: number;
  offset: number;
}

export interface FileEvent {
  id: number;
  at: string;
  kind: FileEventKind;
  actor_kind: string | null;
  actor_name: string | null;
  summary: string | null;
  path_before: string | null;
  path_after: string | null;
  size_before: number | null;
  size_after: number | null;
  transfer_id: string | null;
  webhook_source: string | null;
  backup_capture_id: string | null;
  edit_job_id: string | null;
  detail: Record<string, unknown> | null;
}

/** The file's row as stored: what the list shows, and the identity facts. */
export interface FileRow {
  id: number;
  media_type: FileLibrary;
  rel_path: string;
  size: number;
  mtime: number;
  state: "arrived" | "edited" | "removed";
  quality: string | null;
  segment_uid: string | null;
  quick_hash: string | null;
  arrived_at: string | null;
  arrived_via: string | null;
  last_synced_at: string | null;
  last_checked_at: string | null;
  first_seen_at: string | null;
}

/** `GET /media-files/<id>`: the row, its title, and its history newest first. */
export interface FileDetail {
  file: FileRow;
  title: {
    id: number;
    folder: string | null;
    title: string | null;
    year: number | null;
    source: string | null;
    tmdb_id: number | null;
    /** Missing from a backend older than the 2.3.6 page. */
    tmdb_kind?: "movie" | "tv" | null;
    media_type: FileLibrary | null;
    /** TMDB poster path, when the title has one. */
    poster: string | null;
  } | null;
  events: FileEvent[];
}
