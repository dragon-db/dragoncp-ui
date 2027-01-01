import type { MediaRead } from "@/lib/media-tools-types";
/**
 * The Backups vocabulary.
 *
 * A **slot** is one movie or one episode. A **capture** (on screen: a
 * "version") is one earlier file of that slot, plus the subtitles and info
 * files that travelled with it. The library holds the current file; Backups
 * holds the earlier ones, newest first.
 *
 * Everything that changes a file here is a **run** of the Backup Engine: seven
 * stages, a record of each step, and one line per file. A restore is a swap:
 * the kept version goes back to the library and the file the library held
 * becomes a kept version. Undo swaps them back.
 */

export type BackupLibrary = "movies" | "shows" | "anime";

export type CaptureKind = "slot" | "extras" | "unsorted";

export type CaptureReason =
  | "sync_replace"
  | "explore_replace"
  | "explore_repair"
  | "restore_swap"
  | "track_edit"
  | "file_manager_delete"
  | "manual_backup";

export interface CaptureFile {
  relative_path: string;
  original_path: string;
  file_size: number;
  modified_time: number;
  is_media: 0 | 1;
  /** Where the file goes back to, inside its library. Absent for the oldest versions. */
  library_path?: string | null;
  /** `video`, `subtitle`, `artwork`, `info`… */
  role?: string | null;
  season_number?: number | null;
  episode_number?: number | null;
}

/** One Backup Engine run that touched a version: how it got here, or left. */
export interface VersionRun {
  run_id: string;
  files: number;
  actions: string[];
  kind: string;
  kind_label: string;
  state: string;
  state_label: string;
  label: string | null;
  message: string | null;
  created_at: string | null;
  finished_at: string | null;
}

export interface Capture {
  capture_id: string;
  library: BackupLibrary | null;
  title: string | null;
  season_number: number | null;
  episode_number: number | null;
  release_year: string | null;
  slot_key: string | null;
  capture_path: string;
  captured_at: string;
  source_transfer_id: string | null;
  source_ref: string | null;
  reason: CaptureReason | string | null;
  kind: CaptureKind;
  file_count: number;
  total_size: number;
  pinned: 0 | 1;
  /** Whether the files are still on the backup disk, and nothing else. */
  status: "present" | "files_removed";
  /** When this version was last put back into the library, if it ever was. */
  restored_at: string | null;
  /** Who put it back. Absent for a restore that predates attribution. */
  restored_by_kind?: "admin" | "automated" | "system" | null;
  restored_by_name?: string | null;
  restored_by_account_id?: number | null;
  /** Why this version exists, in words, from the server. */
  reason_label?: string;
  /** The kind of run that made it, and that kind in words. */
  origin?: string | null;
  origin_label?: string | null;
  /** The run that made it. */
  run_id?: string | null;
  /** Set on a version a restore swapped out: what took its place. */
  swap?: Record<string, unknown> | null;
  /** Present on the detail endpoints only. */
  files?: CaptureFile[];
  slot_keys?: string[];
  display?: string;
  /** One version's detail only: every run that touched it, newest first. */
  runs?: VersionRun[];
  /** One version's detail only: where it goes back to, and whether it can. */
  link?: VersionLink;
}

/** What the library currently holds for a slot, if anything. */
export interface CurrentOccupant {
  path: string;
  name: string;
  size: number;
  directory: string;
  mtime?: number | null;
  /** The same file, as a path inside its library. */
  library_path?: string;
}

export interface SlotDetail {
  slot_key: string;
  display: string;
  captures: Capture[];
  current: CurrentOccupant | null;
}

export interface TitleSummary {
  library: BackupLibrary;
  title: string;
  capture_count: number;
  total_size: number;
  latest_captured_at: string;
}

/** One file of a kept version and the exact place it goes back to. */
export interface RestoreOperation {
  capture_id: string;
  relative_path: string;
  /** Where it goes, as a full path on the media server. */
  target: string;
  /** The same place, inside its library. */
  library_path: string;
  /** The library file whose place it takes, or null when the place is empty. */
  replaces: string | null;
  replaces_size: number;
  file_size: number;
  is_media: boolean;
  role: string;
  display: string;
}

/** A library file a restore moves into Backups, kept as a new version. */
export interface DisplacedFile {
  path: string;
  name: string;
  size: number;
  why: "occupant" | "sidecar" | "in_the_way" | string;
  /** `why`, in words: "the file the library holds now". */
  why_text: string;
  because: string;
  library_path: string;
  /** The returning file has the same name, so this one must leave first. */
  same_name: boolean;
}

/** One version's part of a restore. */
export interface RestoreVersionPlan {
  capture_id: string;
  display: string;
  slot_display: string;
  library: string;
  title: string;
  kind: CaptureKind | null;
  captured_at: string | null;
  reason: string | null;
  target_dir: string;
  operations: RestoreOperation[];
  displaced: DisplacedFile[];
  warnings: string[];
  blocked: string | null;
  total_size: number;
  replaces_count: number;
  /** The library holds this very file: a restore would change nothing. */
  same_as_library: boolean;
}

/**
 * Exactly what a restore would do. The same plan backs the preview and the
 * run, so what is approved is what happens.
 */
export interface RestorePlan {
  /** The first version's facts, repeated at the top for a one-version preview. */
  capture_id: string | null;
  slot_display: string;
  library: string;
  target_dir: string;
  operations: RestoreOperation[];
  warnings: string[];
  /** Set when the restore cannot run at all, and says why. */
  blocked: string | null;
  total_size: number;
  replaces_count: number;
  versions: RestoreVersionPlan[];
  /** Every library file the restore moves into Backups. */
  displaced: DisplacedFile[];
  /** Backups and the library are on one disk: every move is a rename. */
  instant: boolean;
  method: "rename" | "copy";
}

/** Someone watching a file a restore or an undo would move. */
export interface WatchingStream {
  path: string;
  title?: string | null;
  user?: string | null;
  device?: string | null;
  paused?: boolean;
}

/** What the server says after a restore was asked for. */
export interface RestoreAnswer extends Partial<RestorePlan> {
  status: string;
  message: string;
  run_id?: string;
  state?: string;
  /** Test mode: the run only rehearsed. Nothing moved. */
  rehearsed?: boolean;
  dry_run?: boolean;
  /** Another disk: the restore carries on in the background. */
  running?: boolean;
  /** The versions the library's files became. */
  swapped_into?: string[];
}

/** What the server says after an undo was asked for. */
export interface UndoAnswer {
  status: string;
  message: string;
  run_id?: string;
  restore_run?: string;
  state?: string;
  rehearsed?: boolean;
  running?: boolean;
  playback?: string;
  watching?: WatchingStream[];
}

/** The auto-delete rule, as saved. 0 switches an optional part off. */
export interface RetentionRule {
  enabled: boolean;
  keep: number;
  grace_hours: number;
  /** A different "keep" for one library. 0 = use `keep`. */
  keep_movies: number;
  keep_shows: number;
  keep_anime: number;
  /** Remove any version older than this many days. 0 = off. */
  max_age_days: number;
  /** Remove kept artwork and info files older than this. 0 = off. */
  extras_days: number;
  /** Remove unidentified files older than this. 0 = off. */
  unidentified_days: number;
  /** Keep Backups under this many GB. 0 = off. */
  max_gb: number;
  /** Also run once a day. */
  daily: boolean;
  /** False when there is no database store, so the rule is env-file only. */
  editable?: boolean;
  /** The rule, one plain sentence per part. */
  in_words?: string[];
}

/** The numbers and switches of the rule that can be sent to the server. */
export type RetentionInput = Partial<
  Pick<
    RetentionRule,
    | "enabled"
    | "keep"
    | "grace_hours"
    | "keep_movies"
    | "keep_shows"
    | "keep_anime"
    | "max_age_days"
    | "extras_days"
    | "unidentified_days"
    | "max_gb"
    | "daily"
  >
>;

/** One version a deletion would remove. */
export interface DeleteCandidate {
  capture_id: string;
  display: string;
  captured_at: string;
  total_size: number;
  file_count: number;
  pinned: boolean;
  /** Relative to the backup base — what the index stores. */
  capture_path: string;
  /** The absolute folder on the backup disk, when the server could resolve it. */
  capture_dir: string | null;
  /**
   * The files this version holds. Populated for the versions the dialog
   * actually lists; beyond that the server sends an empty list rather than
   * reading file rows nobody will see. `DeletePreview.detailed` says how many.
   *
   * Optional because the field is newer than the endpoint: a server that has
   * not been restarted answers without it, and a confirmation dialog for a
   * deletion with no undo must degrade to fewer facts rather than to a crash.
   */
  files?: HistoryFile[];
}

export interface DeletePreview {
  captures: DeleteCandidate[];
  count: number;
  total_size: number;
  /** Held back because they are pinned. Reported, never silently absorbed. */
  skipped_pinned: number;
  /** How many candidates carry their file paths. */
  detailed?: number;
}

export interface DeleteResult {
  deleted: string[];
  deleted_count: number;
  reclaimed: number;
  skipped_pinned: number;
  errors: string[];
  /** Not deleted because a restore or an undo is using them right now. */
  held_back?: Array<{ capture_id: string; display: string; reason: string }>;
  message: string;
  /** The Backup Engine run that did it. */
  run_id?: string | null;
  /** Test mode: nothing was deleted. */
  rehearsed?: boolean;
}

export type SlotSort = "recent" | "size";

export interface DiskUsage {
  total: number;
  used: number;
  free: number;
  percent_used: number;
}

export interface BackupTotals {
  capture_count: number;
  total_size: number;
  file_count: number;
  pinned_count: number;
  unsorted_count: number;
  slot_count: number;
}

/** Where the space in Backups goes, counted by the server from the index. */
export interface StorageBreakdown {
  by_library: Array<{ library: string; versions: number; size: number; titles: number }>;
  by_reason: Array<{ reason: string; versions: number; size: number }>;
  by_kind: Array<{ kind: CaptureKind | string; versions: number; size: number; pinned: number }>;
  largest_titles: Array<{ library: string | null; title: string; versions: number; size: number }>;
}

export interface BackupsOverview {
  configured: boolean;
  backup_path_set: boolean;
  totals: BackupTotals;
  disk: DiskUsage | null;
  retention: RetentionRule;
  breakdown?: StorageBreakdown;
  /** Why a version exists, by reason id. */
  reasons?: Record<string, string>;
  libraries: Array<{
    library: BackupLibrary;
    title_count: number;
    capture_count: number;
    total_size: number;
  }>;
  /** How many versions have a clean place to go back to, and the last check. */
  links?: {
    by_group: Partial<Record<LinkGroup, IndexTally>>;
    by_state: Record<string, IndexTally>;
    by_flag: Record<string, IndexTally>;
    check: IndexCheck;
  };
}

/* ===== The index: where every kept file belongs ===== */

/**
 * `ok` has a clean place to go back to, `review` does not, `reclaim` is the
 * very file the library holds, and `unknown` cannot be judged right now.
 */
export type LinkGroup = "ok" | "review" | "reclaim" | "unknown";

export interface IndexTally {
  versions: number;
  size: number;
}

/** Where a version goes back to, worked out from what the library holds now. */
export interface VersionLink {
  state: string;
  label: string;
  explain: string;
  group: LinkGroup;
  /** Null when it cannot be judged right now. */
  restorable: boolean | null;
  flags: Array<{ id: string; label: string }>;
  title_folder: string | null;
  /** The place in the library its main file goes back to. */
  target: string | null;
  /** The file the library holds for it now. */
  current: { name: string; size: number; library_path: string } | null;
}

export interface IndexFile {
  name: string;
  size: number;
  is_media: boolean;
  role: string | null;
  library_path: string | null;
  /** `derived`: worked out from its folder, not written down when it was kept. */
  path_source: "recorded" | "derived" | null;
  season_number: number | null;
  episode_number: number | null;
  media_file_id: number | null;
  fingerprinted: boolean;
}

/** One kept version as the Index and Review tabs list it. */
export interface IndexVersion {
  capture_id: string;
  kind: CaptureKind;
  display: string;
  library: BackupLibrary | null;
  title: string | null;
  title_folder: string | null;
  media_title_id: number | null;
  season_number: number | null;
  episode_number: number | null;
  release_year: string | null;
  captured_at: string;
  reason: string | null;
  reason_label: string;
  origin: string | null;
  run_id: string | null;
  pinned: boolean;
  total_size: number;
  file_count: number;
  capture_path: string;
  checked_at: string | null;
  link: VersionLink;
  files: IndexFile[];
}

/** The last comparison of the Backups folder with the index. */
export interface IndexCheck {
  checked_at: string | null;
  ok: boolean | null;
  in_step: boolean | null;
  summary: string | null;
  run_id: string | null;
  not_listed: Array<{ path: string; why: string }>;
  test_mode: boolean;
}

export interface IndexStateDef {
  id: string;
  label: string;
  explain: string;
  group: LinkGroup;
  restorable: boolean | null;
}

export interface BackupIndex {
  /** Over the whole index, before the filters. */
  counts: {
    versions: number;
    files: number;
    size: number;
    /** The versions auto-delete never removes. */
    pinned: IndexTally;
    by_state: Record<string, IndexTally>;
    by_group: Partial<Record<LinkGroup, IndexTally>>;
    by_library: Record<string, IndexTally>;
    by_flag: Record<string, IndexTally>;
    /** Per season number, of what the other filters leave (before the season filter). */
    by_season?: Record<string, IndexTally>;
  };
  /** How many versions match the filters. */
  total: number;
  /** One page of whole titles when the list is paged by title. */
  versions: IndexVersion[];
  /** Paged by title: how many titles match, where this page starts and how many it holds. */
  titles_total?: number;
  titles_offset?: number;
  titles_shown?: number;
  states: {
    states: IndexStateDef[];
    flags: Array<{ id: string; label: string }>;
    leftovers: Array<{ id: string; label: string }>;
  };
  check: IndexCheck;
}

/** Something in the Backups folder that is no kept version. */
export interface Leftover {
  path: string;
  kind: string;
  label: string;
  size: number;
  files: number;
  is_folder: boolean;
  modified_at: string | null;
  removable: boolean;
  why_not: string | null;
}

export interface ReviewGroup {
  id: string;
  label: string;
  explain: string;
  group: LinkGroup;
  versions: IndexVersion[];
  size: number;
}

/** Everything worth a look, and nothing else. */
export interface BackupReview {
  groups: ReviewGroup[];
  leftovers: Leftover[];
  totals: {
    versions: number;
    size: number;
    leftovers: number;
    leftover_size: number;
    removable_leftovers: number;
  };
  check: IndexCheck;
  test_mode: boolean;
}

/** What "Check now" found and filled in. */
export interface IndexCheckResult {
  status: string;
  message: string;
  ok: boolean;
  in_step?: boolean;
  summary: string;
  changed: boolean;
  not_listed: Array<{ path: string; why: string }>;
  versions: number;
  run_id: string | null;
}

export interface LeftoversResult {
  status: string;
  message: string;
  removed: string[];
  refused: Array<{ path: string; why: string }>;
  errors: string[];
  reclaimed: number;
  run_id: string | null;
  /** Test mode: nothing was removed. */
  rehearsed: boolean;
}

/** Which part of the auto-delete rule chose a version. */
export type RuleId = "keep" | "max_age" | "extras_age" | "unidentified_age" | "storage_cap";

/** One version in the auto-delete queue, as the rule itself chose it. */
export interface AutoDeleteQueueItem {
  version: IndexVersion;
  rule: RuleId;
  why: string;
  /** The next run removes it. */
  due_now: boolean;
  /** When it becomes due if nothing in Backups changes until then. */
  eligible_at: string | null;
}

/** What "keep the newest N" would delete out of the ticked versions. */
export interface KeepNewestPreview {
  keep: number;
  /** How many were ticked, and how many of them stay. */
  selected: number;
  staying: number;
  candidates: PruneCandidate[];
  candidate_count: number;
  candidate_size: number;
  test_mode: boolean;
}

/** `GET /api/backups/retention/queue`: due now, and due within `days`. */
export interface AutoDeleteQueue {
  rule: RetentionRule;
  days: number;
  items: AutoDeleteQueueItem[];
  due_now_count: number;
  soon_count: number;
  total_size: number;
  test_mode: boolean;
}

export const RULE_LABELS: Record<string, string> = {
  keep: "More than the newest kept",
  max_age: "Older than the age limit",
  extras_age: "Old artwork and info files",
  unidentified_age: "Old unidentified files",
  storage_cap: "Over the size limit",
};

export interface PruneCandidate {
  capture_id: string;
  slot_key: string;
  display: string;
  captured_at: string;
  total_size: number;
  capture_path: string;
  kind?: CaptureKind | null;
  /** The part of the rule that chose it, and that part in a sentence. */
  rule?: RuleId | string;
  why?: string;
}

/** What the rule would remove right now. Reads only. */
export interface RetentionPreview {
  rule: RetentionRule;
  keep: number;
  grace_hours: number;
  applied: boolean;
  candidates: PruneCandidate[];
  candidate_count: number;
  candidate_size: number;
  by_rule: Record<string, { count: number; size: number }>;
  /** Test mode: "Run now" would remove nothing. */
  test_mode: boolean;
}

/** What "Run now" did. */
export interface RetentionRunResult {
  status: string;
  message: string;
  ran: boolean;
  /** Why it did not run, when it did not. */
  why: string;
  run_id: string | null;
  deleted: string[];
  /** Chosen by the rule now, but not in the list that was approved. Left alone. */
  not_previewed?: string[];
  deleted_count: number;
  reclaimed: number;
  errors: string[];
}

/* ===== The Backup Engine's runs ===== */

export type RunStageStatus =
  "pending" | "running" | "waiting" | "passed" | "skipped" | "failed" | "refused";

export interface BackupStageDef {
  id: string;
  label: string;
  tagline: string;
  description: string;
}

export interface BackupKindDef {
  id: string;
  label: string;
  description: string;
  stages: Record<string, { mode: "run" | "diff" | "skip"; note: string }>;
}

export interface BackupEventDef {
  name: string;
  stage: string;
  description: string;
}

/** The flow the engine runs, as data: the screen draws what the engine does. */
export interface BackupCatalogue {
  stages: BackupStageDef[];
  kinds: BackupKindDef[];
  stage_statuses: RunStageStatus[];
  states: { labels: Record<string, string> } & Record<string, unknown>;
  reasons: Record<string, string>;
  events: BackupEventDef[];
}

/** Whether a restore can still be undone, and why not when it cannot. */
export interface UndoState {
  available: boolean;
  reason: string;
  /** The run that undid it, when it was undone. */
  undone_by?: string | null;
  returns?: number;
  comes_back?: number;
}

/** One version a restore put back, as a list row carries it. */
export interface RestoredVersion {
  capture_id: string;
  slot_keys: string[];
  /** `S01E02`, `movie` or `extras`. Two for a double episode. */
  wheres: string[];
}

/** A run as a list row. */
export interface BackupRun {
  run_id: string;
  kind: string;
  kind_label: string;
  state: string;
  state_label: string;
  /** Still waiting for a copy, or working. */
  live: boolean;
  current_stage: string | null;
  outcome: "ok" | "failed" | "skipped" | null;
  outcome_message: string | null;
  label: string | null;
  library: BackupLibrary | string | null;
  title: string | null;
  season_number: number | null;
  source_ref: string | null;
  transfer_id: string | null;
  sync_run_id: string | null;
  parent_run_id: string | null;
  requested_by_kind: string | null;
  requested_by_name: string | null;
  /** Test mode: rehearsed, nothing moved. */
  rehearsal: 0 | 1;
  expected_files: number;
  actual_files: number;
  failed_files: number;
  skipped_files: number;
  bytes_moved: number;
  options: {
    capture_ids?: string[];
    undone_by?: string | null;
    restore_run?: string | null;
    /** "Back up now" only: how far the copying is. */
    progress?: { copied: number; total: number; checking: boolean };
  } & Record<string, unknown>;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
  /** List rows: each stage's status by id. */
  stages: Record<string, RunStageStatus>;
  /** Restores only. */
  undo?: UndoState;
  /** Restores in a list only: which versions, and the episodes they cover. */
  restored?: RestoredVersion[];
}

export interface BackupRunList {
  runs: BackupRun[];
  total: number;
  limit: number;
  offset: number;
}

/** One stage of one run. */
export interface BackupRunStage extends BackupStageDef {
  status: RunStageStatus;
  summary: string | null;
  detail: Record<string, unknown> | null;
  started_at: string | null;
  finished_at: string | null;
  mode: "run" | "diff" | "skip";
  /** Why this kind of run does the stage differently, or skips it. */
  note: string;
}

/** One record a run wrote: a fixed name, how it ended, and a sentence. */
export interface BackupRunEvent {
  id: number;
  run_id: string;
  stage: string;
  event: string;
  outcome: "ok" | "failed" | "skipped" | string;
  reason: string | null;
  level: string;
  message: string;
  data: Record<string, unknown> | null;
  created_at: string;
}

/** One file a run touched. */
export interface BackupRunItem {
  id: number;
  run_id: string;
  seq: number;
  /** `keep`, `place`, `return`, `remove`, `aside`, `put_back`… */
  action: string;
  state: "planned" | "done" | "failed" | "skipped" | string;
  reason: string | null;
  library: string | null;
  library_path: string | null;
  title: string | null;
  season_number: number | null;
  episode_number: number | null;
  role: string | null;
  size: number | null;
  from_path: string | null;
  to_path: string | null;
  capture_id: string | null;
  /** `rename` or `copy`. */
  method: string | null;
  data: Record<string, unknown>;
  updated_at: string;
}

/** One run in full. */
export interface BackupRunDetail extends Omit<BackupRun, "stages"> {
  stages: BackupRunStage[];
  events: BackupRunEvent[];
  items: BackupRunItem[];
}

/** How many runs of each kind ended in each state. */
export interface RunTally {
  kind: string;
  state: string;
  n: number;
  last_at: string | null;
}

export interface BackupCoverage {
  events: Array<
    BackupEventDef & {
      runs: number;
      ok: number;
      failed: number;
      skipped: number;
      first_at: string | null;
      last_at: string | null;
      never_run: boolean;
    }
  >;
  runs: RunTally[];
  kinds: Array<{ id: string; label: string }>;
}

/* ===== Kept versions of one title, for Explore ===== */

/**
 * A version as Explore lists it. `where` is `S01E02`, `movie` or `extras`;
 * `wheres` is every one of them it covers: two for a double episode.
 */
export interface MediaVersion extends Capture {
  where: string;
  wheres: string[];
  display: string;
  reason_label: string;
  slot_keys: string[];
  files: CaptureFile[];
}

export interface MediaEpisodeSummary {
  key: string;
  versions: number;
  size: number;
  newest: string | null;
  season: number | null;
  episode: number | null;
  slot_key: string | null;
}

export interface MediaVersions {
  library: string;
  folder: string;
  season: number | null;
  media_title_id: number | null;
  versions: MediaVersion[];
  /** Keyed `S01E02`, `movie` or `extras`. */
  episodes: Record<string, MediaEpisodeSummary>;
  total: number;
  total_size: number;
}

/** `S01E02`, the way the server keys an episode. */
export function episodeKey(
  season: number | null | undefined,
  episode: number | null | undefined
): string | null {
  if (episode === null || episode === undefined) return null;
  const pad = (value: number) => String(value).padStart(2, "0");
  return `S${pad(season ?? 0)}E${pad(episode)}`;
}

export interface RebuildResult {
  indexed: number;
  files: number;
  total_size: number;
  unsorted: number;
  removed: number;
  /** Capture folders renamed because another folder already had that id. */
  repaired: number;
  errors: string[];
  message: string;
  /**
   * With `status: "needs_confirm"`: nothing was changed, because the Backups
   * folder looks unmounted while this many versions are listed.
   */
  listed?: number;
}

/* ===== History =====
 *
 * What the Backups feature did, read back from the activity trail. The server
 * describes every version it removes BEFORE removing it, because afterwards
 * there is nothing left to read — so these entries are the only record of a
 * file that no longer exists anywhere.
 */

/** One file inside a version an entry describes. */
export interface HistoryFile {
  name: string;
  relative_path: string;
  /** Where it lived in the media library. Absent for index-rebuilt versions. */
  original_path: string | null;
  /** Where the kept copy sat on the backup disk. */
  backup_path: string | null;
  file_size: number;
  is_media: boolean;
}

/** One stored version an entry created or removed. */
export interface HistoryItem {
  capture_id: string;
  display: string;
  library: BackupLibrary | null;
  title: string | null;
  season_number: number | null;
  episode_number: number | null;
  release_year: string | null;
  slot_key: string | null;
  kind: CaptureKind | null;
  reason: CaptureReason | string | null;
  captured_at: string | null;
  pinned: boolean;
  total_size: number;
  file_count: number;
  capture_path: string;
  /** The absolute folder on the backup disk, when the server could resolve it. */
  capture_dir: string | null;
  /**
   * Absent on entries recorded before deletions described what they removed.
   * These come out of a database that holds every shape the trail has ever
   * had, so nothing here may be assumed present.
   */
  files?: HistoryFile[];
  files_omitted?: number;
}

export interface HistoryDetail {
  /** True when nothing and nobody asked for it: auto-delete. */
  automatic?: boolean;
  items?: HistoryItem[];
  /** Items beyond the recorded cap. Counted, never dropped silently. */
  omitted?: number;
  titles?: string[];
  deleted_count?: number;
  reclaimed_bytes?: number;
  created_count?: number;
  kept_bytes?: number;
  keep?: number;
  grace_hours?: number;
  skipped_pinned?: number;
  by_slot?: boolean;
  legacy_endpoint?: boolean;
  /** The Backup Engine run that did it, on entries written since runs exist. */
  backup_run?: string | null;
}

/** The filter chips above the history list. */
export type HistoryLens = "all" | "removed" | "kept" | "restored";

/** Which actions each lens covers. Empty means every backup action. */
export const HISTORY_LENS_ACTIONS: Record<HistoryLens, string[]> = {
  all: [],
  removed: [
    "backup.retention_apply",
    "backup.delete",
    "backup.bulk_delete",
    "backup.clear_unsorted",
  ],
  kept: ["backup.capture", "backup.manual"],
  restored: ["backup.restore", "backup.undo"],
};

export const HISTORY_ACTION_LABELS: Record<string, string> = {
  "backup.capture": "Kept",
  "backup.manual": "Backed up by hand",
  "backup.restore": "Restored",
  "backup.undo": "Restore undone",
  "backup.delete": "Deleted",
  "backup.bulk_delete": "Deleted",
  "backup.clear_unsorted": "Cleared",
  "backup.retention_apply": "Auto-deleted",
  "backup.retention_save": "Rule changed",
  "backup.pin": "Pinned",
  "backup.unpin": "Unpinned",
  "backup.rebuild_index": "Reindexed",
  "backup.index_check": "Index checked",
  "backup.remove_leftovers": "Leftovers removed",
  "backup.migrate": "Migrated",
};

/** Actions that destroyed something. Coloured and worded as such. */
export const HISTORY_DESTRUCTIVE = new Set([
  "backup.delete",
  "backup.bulk_delete",
  "backup.clear_unsorted",
  "backup.retention_apply",
]);

export const LIBRARY_LABELS: Record<BackupLibrary, string> = {
  movies: "Movies",
  shows: "TV Shows",
  anime: "Anime",
};

/** The four restore-status groups shown as filter chips on Backups. */
export const LINK_GROUPS: Array<{ id: LinkGroup; label: string; hint: string }> = [
  { id: "ok", label: "Restorable", hint: "Has a valid library target and can be restored." },
  {
    id: "review",
    label: "Needs review",
    hint: "Missing target, unmatched title, or non-video backup requiring an admin decision.",
  },
  {
    id: "reclaim",
    label: "Duplicate",
    hint: "Identical to the file currently in the library — safe to delete.",
  },
  { id: "unknown", label: "Unchecked", hint: "Library disk could not be read to verify status." },
];

/**
 * Why a kept version exists, for the rows that come without `reason_label`
 * (the activity trail). The server sends the same words with every version.
 */
export const REASON_LABELS: Record<string, string> = {
  sync_replace: "Replaced by a sync",
  explore_replace: "Replaced from Explore",
  explore_repair: "Removed by an Explore repair",
  track_edit: "Original of an edited file",
  file_manager_delete: "Deleted in the file manager",
  restore_swap: "Swapped out by a restore",
  manual_backup: "Backed up by hand",
};

/** A version's reason in words: the server's, or the table above. */
export function reasonLabel(capture: { reason?: string | null; reason_label?: string }): string {
  return capture.reason_label || REASON_LABELS[capture.reason ?? ""] || "Kept by DragonCP";
}

/** "Season 01", "Specials", or nothing for a movie. */
export function seasonLabel(season: number | null | undefined): string | null {
  if (season === null || season === undefined) return null;
  return season === 0 ? "Specials" : `Season ${String(season).padStart(2, "0")}`;
}

/** What a file is, as a word for a row. */
const ROLE_WORDS: Record<string, string> = {
  video: "Video",
  subtitle: "Subtitle",
  metadata: "Info file",
  artwork: "Artwork",
  other: "Other file",
  version: "Version",
  leftover: "Leftover",
};

export function roleWord(role: string | null | undefined): string {
  return ROLE_WORDS[role ?? ""] ?? "File";
}

/** What a run did with one file, as a word. */
const ACTION_WORDS: Record<string, string> = {
  copy: "Copied to Backups",
  keep: "Kept in Backups",
  aside: "Set aside",
  place: "Put back in the library",
  return: "Returned to Backups",
  remove: "Deleted from Backups",
  put_back: "Put back in the library",
};

export function actionWord(action: string): string {
  return ACTION_WORDS[action] ?? action;
}

/** "Example Show · S01E02", "Example Film", or the library alone. */
export function mediaLine(item: {
  title?: string | null;
  season_number?: number | null;
  episode_number?: number | null;
}): string {
  const code =
    episodeKey(item.season_number, item.episode_number) ??
    (item.season_number != null ? seasonLabel(item.season_number) : null);
  return [item.title, code].filter(Boolean).join(" · ");
}

/**
 * One kept file and the file in the library now, each read by the media
 * tools: `POST /api/backups/captures/<id>/compare`. `current` is the file a
 * restore would swap with; it is null when nothing is in the library in its place.
 */
export interface VersionComparison {
  capture_id: string;
  file: string;
  kept: MediaRead & { size: number | null };
  current: (MediaRead & { size: number | null }) | null;
  current_file: string | null;
  /** Why no library file can be compared with, or which one was when there are several. */
  note?: string | null;
}

/** One video "Back up now" was asked for: `POST /api/backups/manual/plan`. */
export interface BackUpFile {
  path: string;
  name: string;
  where: string | null;
  size: number;
  /** Subtitles and info files that go along. */
  others: number;
  total: number;
  state: "ready" | "kept" | "blocked";
  why: string;
  /** The copy made by hand earlier that still is this file. */
  kept: { capture_id: string; captured_at: string | null; pinned: boolean } | null;
}

/** What "Back up now" would do. Sent back as `seen`, so only this is what runs. */
export interface BackUpPlan {
  library: BackupLibrary;
  label: string;
  seen: string;
  files: BackUpFile[];
  copy_bytes: number;
  free_bytes: number | null;
  spare_bytes: number;
  room: boolean;
  blocked: string | null;
  /** Versions auto-delete would no longer keep beside this copy. */
  pushes_out: Array<{
    capture_id: string;
    display: string;
    captured_at: string;
    total_size: number;
    reason_label: string;
  }>;
  test_mode: boolean;
  /** The backup that is being copied right now, if there is one. */
  running: string | null;
}

export interface BackUpAnswer {
  status: string;
  message: string;
  run_id: string;
  state: string;
  running?: boolean;
  rehearsed?: boolean;
}
