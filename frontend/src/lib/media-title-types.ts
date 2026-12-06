/** The title table: every show and film on the media server (`/api/media-titles`). */

export type TitleSource = "sonarr" | "radarr" | "local";
export type TmdbMatchedBy = "radarr" | "sonarr" | "auto" | "admin";

export interface MediaTitle {
  id: number;
  source: TitleSource;
  media_type: "movies" | "tvshows" | "anime" | null;
  folder: string | null;
  title: string | null;
  year: number | null;
  in_service: boolean;
  tmdb: {
    kind: "movie" | "tv";
    id: number;
    name: string | null;
    year: number | null;
    matched_by: TmdbMatchedBy;
    matched_at: string | null;
    picked_by: string | null;
    /** TMDB's poster path ("/abc.jpg"); null when TMDB has none or it is not looked up yet. */
    poster: string | null;
  } | null;
  /** A person said TMDB has nothing for it. */
  tmdb_none: boolean;
  /** When the automatic search last looked and found no single clear match. */
  searched_at: string | null;
}

export interface TitleSummary {
  total: number;
  by_source: Partial<Record<TitleSource, number>>;
  by_type: Record<string, number>;
  tmdb: {
    matched: number;
    by: Partial<Record<TmdbMatchedBy, number>>;
    /** Looked up, and no single clear match: a person picks. */
    needs_pick: number;
    /** Not looked up on TMDB yet. */
    waiting: number;
    none: number;
    /** No TMDB id because another folder here holds its show: one show in two folders. */
    split?: number;
  };
}

/** A title folder as a split show names it. */
export interface FolderRef {
  id: number;
  folder: string | null;
}

/** One show in more than one folder here: the folder holding the TMDB entry first. */
export interface SplitShow {
  tmdb: {
    kind: "movie" | "tv";
    id: number;
    name: string | null;
    year: number | null;
    /** Missing from a backend older than the 2.3.6 page. */
    poster?: string | null;
  };
  titles: (FolderRef & { media_type: string | null; source: TitleSource })[];
}

export interface TitleScanResult {
  /** Titles each service listed, or why it was skipped. */
  catalogues?: Partial<Record<"sonarr" | "radarr", number | string>>;
  folders?: {
    ok: boolean;
    reason?: string;
    folders?: number;
    added?: number;
    learned?: number;
    typed?: number;
    forgotten?: number;
  };
  tmdb?: {
    skipped?: string;
    stopped?: string;
    total?: number;
    matched?: number;
    needs_pick?: number;
    /** Titles whose show another folder here holds. */
    split?: number;
    failed?: number;
  };
  /** The last pass: posters of matched titles that had none recorded. */
  posters?: {
    stopped?: string;
    total?: number;
    found?: number;
    none?: number;
    /** Still not answered after both rounds; the next scan asks again. */
    failed?: number;
    /** How many went to the second round. */
    again?: number;
  };
}

export interface TitleScan {
  running: boolean;
  phase?: "catalogues" | "folders" | "tmdb" | "posters" | "posters-again" | "done" | "failed";
  started_at?: string;
  started_by?: string | null;
  finished_at?: string;
  done?: number;
  total?: number;
  result?: TitleScanResult;
  error?: string | null;
}

export interface TitlesOverview {
  summary: TitleSummary;
  /** Missing from a backend older than this page. */
  splits?: SplitShow[];
  scan: TitleScan;
  tmdb_key: boolean;
}

export interface TmdbCandidate {
  tmdb_id: number;
  name: string;
  original_name: string;
  year: number | null;
  overview: string;
  poster_path: string | null;
  /** Another folder here already has this entry. */
  held_by?: (FolderRef & { source: TitleSource }) | null;
}

/** `PUT /media-titles/{id}/tmdb`. */
export interface TitlePick {
  title: MediaTitle;
  /** The folder that held this entry and lost it to the pick. */
  took_from?: FolderRef | null;
}

export interface TmdbCandidates {
  title: MediaTitle;
  query: string;
  kind: "movie" | "tv";
  results: TmdbCandidate[];
}

/**
 * A title's TMDB state, as the Media index list filters it. The list holds
 * titles with a folder here only, so there is no "no folder" state. `split`:
 * both folders of a show in two folders (the matched one is also `matched`).
 */
export type TitleState = "matched" | "split" | "pick" | "waiting" | "none";

export interface TitleListItem extends MediaTitle {
  /** Video files the master media table holds for it on the media server. */
  files: { count: number; bytes: number };
  /** The other folders of the same show, when it is in more than one. */
  split_with?: FolderRef[];
}

/** One page of `GET /media-titles/list`. `counts` ignore the state filter. */
export interface TitleList {
  titles: TitleListItem[];
  total: number;
  counts: Record<"all" | TitleState, number>;
  limit: number;
  offset: number;
}

/** How the title list is ordered: size and files biggest first, year newest first. */
export type TitleSort = "name" | "size" | "files" | "year";

export interface TitleListParams {
  q?: string;
  library?: "movies" | "tvshows" | "anime";
  state?: TitleState;
  sort?: TitleSort;
  limit: number;
  offset: number;
}
