/** Explore's Local view: what the server sends for the media server's own folders. */

export type FileLibrary = "movies" | "tvshows" | "anime";
export type FileAction = "rename" | "move" | "copy" | "merge" | "mkdir" | "delete";

export interface FileLibraryInfo {
  id: FileLibrary;
  label: string;
  /** A folder is set for it. */
  configured: boolean;
  /** That folder can be read right now. */
  available: boolean;
  free_bytes: number | null;
  total_bytes: number | null;
}

export interface FileEntry {
  name: string;
  /** Path inside the library, e.g. "Example Show/Season 01". */
  path: string;
  kind: "folder" | "file" | "link";
  size: number | null;
  /** How many things are directly inside a folder. */
  items: number | null;
  modified: string | null;
  video: boolean;
  /** Every episode a video holds, as the server reads its name: `["S01E01", "S01E02"]`. */
  episodes?: string[];
  /** A poster, backdrop or thumbnail: a file the Local view can show. */
  picture: boolean;
  /** What a move to another disk left behind when it was cut short. */
  leftover: boolean;
  /** A sync is waiting on or copying into this title. */
  busy: boolean;
}

export interface FileListing {
  rehearsal: boolean;
  libraries: FileLibraryInfo[];
  library: FileLibrary;
  path: string;
  crumbs: { name: string; path: string }[];
  entries: FileEntry[];
  /** A sync is using the title this folder belongs to. */
  busy: boolean;
  job: FileJob | null;
}

/**
 * What the Local view says beside each title. Whether the remote server has it
 * comes from the last saved comparison (the server never logs in to answer
 * this), so it can also be "not known": null.
 */
export interface FileFacts {
  library: FileLibrary;
  /** When the disk was read for the counts below. */
  read_at: string | null;
  remote: {
    /** A saved comparison exists and its read of the remote server worked. */
    known: boolean;
    /** It is under a day old: only then is "not on the remote server" trusted. */
    fresh: boolean;
    /** "2 hr ago". */
    when: string | null;
  };
  titles: Record<
    string,
    {
      remote: boolean | null;
      /** Video files in a nested folder, counted from the disk. */
      nested: number;
      /** The same count per season folder. */
      seasons: Record<string, number>;
      /**
       * Episodes still named TBA, counted from the disk. The page counts them
       * from the file records; this stands in before a library is indexed.
       */
      tba: number;
      tba_seasons: Record<string, number>;
    }
  >;
}

export interface FilePlace {
  library: FileLibrary;
  path: string;
  /** As a person reads it: "TV Shows / Example Show / Season 01". */
  text: string;
}

export interface FileStep {
  key: string;
  label: string;
  kind: "folder" | "file" | "link";
  /** `backup` is a delete that is kept in Backups; `delete` removes for good. */
  mode: "rename" | "duplicate" | "create" | "delete" | "backup" | "merge";
  from: FilePlace | null;
  to: FilePlace | null;
  files: number;
  bytes: number;
  state: "ready" | "blocked";
  why: string;
  notes: string[];
  /** A move to another disk: copied, checked, then the original removed. */
  across?: boolean;
  companions?: { from: string; to: string }[];
  /** A merge: files whose name is already taken in the target. */
  stay_count?: number;
  stays?: { path: string; same_size: boolean }[];
  removes_folder?: boolean;
  /**
   * A delete kept in Backups: how many files can be put back from the Backups
   * page, how many are only kept in its folder, and how many links are dropped.
   */
  kept?: { restorable: number; aside: number; links?: number };
}

/** `warn` costs something later (a second copy, a lost link); `note` only informs. */
export interface FileWarning {
  kind: string;
  level: "warn" | "note";
  title: string;
  text: string;
}

export interface FilePlan {
  action: FileAction;
  library: FileLibrary;
  rehearsal: boolean;
  title: string;
  steps: FileStep[];
  warnings: FileWarning[];
  /** A delete only: removed for good instead of kept in Backups. */
  for_good?: boolean;
  /** A delete only: whether Backups can take it, and how many versions it keeps. */
  backups?: { ready: boolean; why: string; keep: number };
  /** Why none of it can run, when that is so. */
  stop: string;
  totals: { ready: number; blocked: number; files: number; bytes: number };
  confirm: { typed: string | null; password: boolean };
  /** Sent back with the run, so the run does only what was shown. */
  seen: string;
}

export interface FileJobStep extends FileStep {
  status: "waiting" | "running" | "done" | "skipped" | "failed";
  message: string;
  removed_folder?: boolean;
}

export interface FileJob {
  job_id: string;
  action: FileAction;
  status: "running" | "done" | "interrupted";
  rehearsal: boolean;
  actor_name: string | null;
  created_at: string;
  finished_at: string | null;
  title: string;
  message: string;
  progress: { copy_bytes?: number; copied_bytes?: number };
  steps: FileJobStep[];
}

/** What the page sends to have an action reviewed, and again to run it. */
export type FileRequest =
  | { action: "rename"; library: FileLibrary; item: string; new_name: string }
  | { action: "mkdir"; library: FileLibrary; path: string; new_name: string }
  | {
      action: "move" | "copy" | "merge";
      library: FileLibrary;
      items: string[];
      to_library: FileLibrary;
      to_path: string;
    }
  | {
      action: "delete";
      library: FileLibrary;
      items: string[];
      /** Remove for good. Left out, the files are kept in Backups. */
      for_good?: true;
    };

/* ---- uploads: files sent from this device into a folder of a library ---- */

export type UploadKind = "video" | "subtitle" | "audio" | "image" | "info" | "stream";

/** What may be uploaded: the kinds, and the file endings of each. */
export interface UploadTypes {
  kinds: { id: UploadKind; label: string; endings: string[] }[];
  /** How much of each file's start the review wants to see. */
  head_bytes: number;
  max_files: number;
  rehearsal: boolean;
}

/** The server's word on one chosen file, before anything is sent. */
export interface UploadVerdict {
  /** The page's own handle on the file, sent back unchanged. */
  key: string;
  name: string;
  kind: UploadKind | null;
  kind_label: string;
  size: number;
  state: "ready" | "blocked";
  why: string;
  notes: string[];
}

export interface UploadReview {
  rehearsal: boolean;
  library: FileLibrary;
  path: string;
  /** "TV Shows / Example Show / Season 01". */
  where: string;
  /** Why nothing can be uploaded here right now, when that is so. */
  stop: string;
  files: UploadVerdict[];
  free_bytes: number | null;
  totals: { ready: number; blocked: number; bytes: number };
}

export interface UploadedFile {
  name: string;
  path: string;
  size: number;
  kind: UploadKind;
  where: string;
  rehearsal: boolean;
  message: string;
  /** What Jellyfin was told about the file, or "" when nobody wanted it told. */
  jellyfin?: string;
}
