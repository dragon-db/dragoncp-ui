import { useEffect, useMemo, useRef, useState } from "react";
import {
  IconAlertTriangle,
  IconArrowBackUp,
  IconArrowRight,
  IconBadgeCc,
  IconCircleCheck,
  IconCircleX,
  IconClockHour4,
  IconFileText,
  IconFlask,
  IconLoader2,
  IconMovie,
  IconPencil,
  IconPlus,
  IconRefresh,
  IconTrash,
  IconVolume,
  IconX,
} from "@tabler/icons-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import {
  useApplyEdit,
  useEditHistory,
  useEditJob,
  useEditPreview,
  useUndoEdit,
  type EditRequest,
} from "@/hooks/useMediaTools";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { channelsLabel } from "@/lib/media-details";
import type {
  EditFile,
  EditJob,
  EditOverrides,
  EditPreview,
  EditRecipe,
  EditTrack,
  NameMode,
  ReplaceRule,
  SubtitleGroup,
  TitleMode,
  WordSuggestion,
} from "@/lib/media-tools-types";
import { cn } from "@/lib/utils";
import { timeAgo } from "@/lib/webhook-grouping";

/**
 * Edit tracks: tidy track names and remove subtitle tracks, for one file, the
 * picked episodes or a whole season.
 *
 * Choices on the left, the result on the right, recomputed by the media
 * server as the choices change: every track's old name struck through beside
 * its new one, removed subtitles in red, and per file whether it is edited in
 * place (seconds) or rewritten (the original kept in Backups). Any single
 * track can be renamed by hand or kept. Apply runs in the background; the
 * page keeps following it after this closes, and Undo puts everything back.
 */

export interface TrackEditScope {
  /** The series or movie folder. */
  title: string;
  /** "Season 01", "3 picked files", "S01E04". */
  label: string;
  paths: string[];
  /** File path -> episode code, for the preview's row labels. */
  codes: Record<string, string>;
}

const DEFAULT_NAMES: EditRecipe["names"] = { video: "clear", audio: "clean", subtitles: "clean" };

const MODE_LABEL: Record<NameMode, string> = {
  keep: "Keep",
  clean: "Clean",
  rewrite: "Rewrite",
  clear: "Clear",
};

const MODE_HELP: Record<NameMode, string> = {
  keep: "Names stay as they are.",
  clean: "Drops release groups, sites and credits; keeps SDH, Forced, Commentary.",
  rewrite: "Built from language and kind: English, English (SDH), Portuguese (Brazil).",
  clear: "No name. Players show the language and format instead.",
};

const VIDEO_HELP: Partial<Record<NameMode, string>> = {
  keep: "Names stay as they are.",
  clean: "Drops release groups, sites and credits.",
  clear: "No name. Video names are almost always encoder credits.",
};

export function TrackEditDialog({
  open,
  onOpenChange,
  mediaType,
  scope,
  jobId,
  onJobStarted,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mediaType: string;
  scope: TrackEditScope | null;
  /** The job this page is following, if any. */
  jobId: string | null;
  onJobStarted: (jobId: string) => void;
}) {
  const [names, setNames] = useState<EditRecipe["names"]>(DEFAULT_NAMES);
  const [title, setTitle] = useState<TitleMode>("clear");
  const [channels, setChannels] = useState(false);
  // null until the operator ticks or unticks a word: until then the ticks
  // are the ones the media server suggests (release group, words removed
  // before).
  const [words, setWords] = useState<string[] | null>(null);
  const [rules, setRules] = useState<ReplaceRule[]>([]);
  const [remove, setRemove] = useState<string[]>([]);
  const [overrides, setOverrides] = useState<EditOverrides>({});
  // Opened while this page's edit is still running: show that job. The
  // dialog is remounted on every open, so this is read once per open.
  const [phase, setPhase] = useState<"edit" | "confirm" | "job">(() => (jobId ? "job" : "edit"));
  const [watching, setWatching] = useState<string | null>(() => jobId);
  const [suggested, setSuggested] = useState<string[] | null>(null);
  const chosen = words ?? suggested;

  const request = useMemo<EditRequest | null>(() => {
    if (!open || !scope || phase === "job") return null;
    return {
      library: mediaType,
      paths: scope.paths,
      recipe: {
        names,
        title,
        channels,
        words: chosen ?? [],
        replace: rules.filter((rule) => rule.find.trim()),
        remove,
      },
      overrides,
    };
  }, [open, scope, phase, mediaType, names, title, channels, chosen, rules, remove, overrides]);
  const settled = useDebouncedValue(request, 250);
  const preview = useEditPreview(settled);
  const data = preview.data;
  // The first answer says which words to pre-tick. Kept from that answer
  // (not every later one), so a preview never re-ticks a word by itself.
  if (suggested === null && data) {
    setSuggested(data.suggestions.filter((s) => s.ticked).map((s) => s.word));
  }

  const history = useEditHistory(mediaType, scope?.title ?? null, open && phase !== "job");
  const lastEdit = history.data?.find((job) => job.kind === "apply" && !job.dry_run);
  const job = useEditJob(phase === "job" ? watching : null);
  const apply = useApplyEdit();
  const undo = useUndoEdit();

  const settling = request !== settled || preview.isFetching || chosen === null;
  const ready = Boolean(data) && !settling && !preview.isError;
  const canApply = ready && data && !data.blocker && data.totals.changed_files > 0;

  const startApply = async () => {
    if (!data || !settled) return;
    const stamps = Object.fromEntries(
      data.files.map((file) => [file.path, { size: file.size, mtime: file.mtime }])
    );
    try {
      const started = await apply.mutateAsync({ ...settled, stamps });
      onJobStarted(started.id);
      setWatching(started.id);
      setPhase("job");
    } catch (error) {
      toast.error(errorText(error, "Could not start the edit."));
      setPhase("edit");
      void preview.refetch();
    }
  };

  const startUndo = async (id: string) => {
    try {
      const started = await undo.mutateAsync(id);
      onJobStarted(started.id);
      setWatching(started.id);
      setPhase("job");
    } catch (error) {
      toast.error(errorText(error, "Could not undo the edit."));
    }
  };

  const backToEdit = () => {
    setOverrides({});
    setWatching(null);
    setPhase("edit");
    void preview.refetch();
    void history.refetch();
  };

  const setOverride = (
    path: string,
    key: string,
    change: { name?: string | null; remove?: boolean }
  ) => {
    setOverrides((old) => {
      const file = { ...(old[path] ?? {}) };
      const next = { ...(file[key] ?? {}), ...change };
      if ("name" in change && change.name === undefined) delete next.name;
      if ("remove" in change && change.remove === undefined) delete next.remove;
      if (Object.keys(next).length) file[key] = next;
      else delete file[key];
      return { ...old, [path]: file };
    });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex h-[min(92vh,940px)] flex-col gap-0 overflow-hidden p-0 sm:max-w-6xl">
        <DialogHeader className="gap-1 border-b border-border px-5 py-4 pr-12">
          <p className="font-mono text-[10px] tracking-[0.14em] text-foreground-3 uppercase">
            Edit tracks
          </p>
          <DialogTitle className="font-display text-[17px] leading-tight font-semibold">
            {scope?.title}
            {scope && <span className="text-brand-hover"> · {scope.label}</span>}
          </DialogTitle>
          <DialogDescription className="text-[12.5px]">
            Tidy track names and remove subtitles on the media server. Nothing changes until you
            press Apply, and Undo puts it back.
          </DialogDescription>
        </DialogHeader>

        {phase === "job" && watching ? (
          <JobView
            job={job.data ?? null}
            codes={scope?.codes ?? {}}
            onUndo={startUndo}
            undoing={undo.isPending}
            onBack={backToEdit}
            onClose={() => onOpenChange(false)}
          />
        ) : (
          <>
            <div className="grid min-h-0 flex-1 grid-cols-1 overflow-y-auto lg:grid-cols-[340px_minmax(0,1fr)] lg:overflow-hidden">
              <aside className="flex flex-col gap-5 border-border px-5 py-4 lg:overflow-y-auto lg:border-r">
                <NamesSection
                  names={names}
                  onNames={setNames}
                  title={title}
                  onTitle={setTitle}
                  channels={channels}
                  onChannels={setChannels}
                />
                <WordsSection
                  suggestions={data?.suggestions ?? []}
                  words={chosen}
                  onWords={setWords}
                  loading={!data}
                />
                <RemoveSection
                  groups={data?.subtitle_groups ?? []}
                  remove={remove}
                  onRemove={setRemove}
                  loading={!data}
                />
                <ReplaceSection rules={rules} onRules={setRules} />
              </aside>
              <section className="flex min-h-0 flex-col lg:overflow-y-auto">
                {lastEdit?.can_undo && (
                  <LastEditStrip
                    job={lastEdit}
                    onUndo={() => startUndo(lastEdit.id)}
                    undoing={undo.isPending}
                  />
                )}
                <PreviewPane
                  preview={data ?? null}
                  error={
                    preview.isError ? errorText(preview.error, "Could not read the files.") : null
                  }
                  settling={settling}
                  codes={scope?.codes ?? {}}
                  onRename={(path, key, name) => setOverride(path, key, { name })}
                  onRemove={(path, key, value) => setOverride(path, key, { remove: value })}
                  onRetry={() => void preview.refetch()}
                />
              </section>
            </div>

            <Footer
              preview={data ?? null}
              ready={ready}
              canApply={Boolean(canApply)}
              confirming={phase === "confirm"}
              starting={apply.isPending}
              onCancel={() => (phase === "confirm" ? setPhase("edit") : onOpenChange(false))}
              onApply={() => {
                if (!data) return;
                if (data.totals.remux_files > 0 && phase !== "confirm" && !data.test_mode) {
                  setPhase("confirm");
                } else {
                  void startApply();
                }
              }}
            />
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

// ------------------------------------------------------------------ choices

function SectionTitle({ children, hint }: { children: React.ReactNode; hint?: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-2">
      <p className="font-mono text-[10px] font-semibold tracking-[0.14em] text-foreground-3 uppercase">
        {children}
      </p>
      {hint && <span className="text-[11px] text-foreground-3">{hint}</span>}
    </div>
  );
}

function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T;
  options: readonly T[];
  onChange: (value: T) => void;
  label: string;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className="flex rounded-md border border-border bg-well p-0.5"
    >
      {options.map((option) => (
        <button
          key={option}
          type="button"
          role="radio"
          aria-checked={value === option}
          onClick={() => onChange(option)}
          className={cn(
            "h-7 flex-1 rounded-[5px] px-2 text-[12px] font-medium transition-colors",
            value === option
              ? "bg-elevated text-foreground shadow-[0_1px_0_rgba(255,255,255,0.04),0_2px_8px_-4px_rgba(0,0,0,0.6)]"
              : "text-muted-foreground hover:text-foreground"
          )}
        >
          {MODE_LABEL[option as NameMode] ?? option}
        </button>
      ))}
    </div>
  );
}

function NamesSection({
  names,
  onNames,
  title,
  onTitle,
  channels,
  onChannels,
}: {
  names: EditRecipe["names"];
  onNames: (names: EditRecipe["names"]) => void;
  title: TitleMode;
  onTitle: (mode: TitleMode) => void;
  channels: boolean;
  onChannels: (value: boolean) => void;
}) {
  const row = (
    kind: "video" | "audio" | "subtitles",
    label: string,
    Icon: typeof IconMovie,
    options: readonly NameMode[]
  ) => (
    <div className="flex flex-col gap-1.5">
      <p className="flex items-center gap-1.5 text-[12.5px] font-medium text-foreground">
        <Icon className="size-3.5 text-muted-foreground" aria-hidden />
        {label}
      </p>
      <Segmented
        label={`${label} names`}
        value={names[kind]}
        options={options}
        onChange={(mode) => onNames({ ...names, [kind]: mode } as EditRecipe["names"])}
      />
      <p className="text-[11px] leading-snug text-foreground-3">
        {kind === "video" ? VIDEO_HELP[names[kind]] : MODE_HELP[names[kind]]}
      </p>
    </div>
  );
  return (
    <section className="flex flex-col gap-3">
      <SectionTitle>Track names</SectionTitle>
      {row("video", "Video", IconMovie, ["keep", "clean", "clear"])}
      {row("audio", "Audio", IconVolume, ["keep", "clean", "rewrite", "clear"])}
      {names.audio === "rewrite" && (
        <label className="-mt-1 flex items-center gap-2 text-[12px] text-foreground-2">
          <Checkbox checked={channels} onCheckedChange={(value) => onChannels(Boolean(value))} />
          Add the channels: English 5.1
        </label>
      )}
      {row("subtitles", "Subtitles", IconBadgeCc, ["keep", "clean", "rewrite", "clear"])}
      <div className="flex flex-col gap-1.5">
        <p className="text-[12.5px] font-medium text-foreground">File title</p>
        <Segmented
          label="File title"
          value={title}
          options={["keep", "clear"] as const}
          onChange={onTitle}
        />
        <p className="text-[11px] leading-snug text-foreground-3">
          {title === "clear"
            ? "Usually the release name. Jellyfin names episodes from their file and metadata."
            : "The title inside the file stays as it is."}
        </p>
      </div>
    </section>
  );
}

const SOURCE_HINT: Record<WordSuggestion["source"], string> = {
  "release group": "The release group in the file names",
  credit: "Credited in brackets or after @ in a track name",
  saved: "You removed this before",
  "track names": "Found in track names",
  yours: "Added by you",
};

function WordsSection({
  suggestions,
  words,
  onWords,
  loading,
}: {
  suggestions: WordSuggestion[];
  words: string[] | null;
  onWords: (words: string[]) => void;
  loading: boolean;
}) {
  const [draft, setDraft] = useState("");
  const [all, setAll] = useState(false);
  const ticked = new Set((words ?? []).map((w) => w.toLowerCase()));
  const list = [...suggestions];
  for (const word of words ?? []) {
    if (!list.some((s) => s.word.toLowerCase() === word.toLowerCase())) {
      list.push({ word, files: 0, ticked: true, source: "yours" });
    }
  }
  list.sort(
    (a, b) =>
      Number(ticked.has(b.word.toLowerCase())) - Number(ticked.has(a.word.toLowerCase())) ||
      b.files - a.files
  );
  const shown = all ? list : list.slice(0, 14);
  const toggle = (word: string) => {
    const current = words ?? [];
    onWords(
      ticked.has(word.toLowerCase())
        ? current.filter((w) => w.toLowerCase() !== word.toLowerCase())
        : [...current, word]
    );
  };
  const add = () => {
    const word = draft.trim();
    if (!word) return;
    if (!ticked.has(word.toLowerCase())) onWords([...(words ?? []), word]);
    setDraft("");
  };

  return (
    <section className="flex flex-col gap-2.5">
      <SectionTitle hint={words ? `${words.length} ticked` : null}>Words to remove</SectionTitle>
      <p className="-mt-1 text-[11px] leading-snug text-foreground-3">
        Removed from every name with the brackets around them. Pre-ticked: release groups and
        credits in brackets, and words you removed before.
      </p>
      {loading ? (
        <div className="flex flex-wrap gap-1.5">
          {[48, 64, 40, 72].map((w) => (
            <Skeleton key={w} className="h-6" style={{ width: w }} />
          ))}
        </div>
      ) : list.length === 0 ? (
        <p className="text-[12px] text-muted-foreground italic">No release words in these names.</p>
      ) : (
        <div className="flex flex-wrap gap-1.5">
          {shown.map((s) => {
            const on = ticked.has(s.word.toLowerCase());
            return (
              <button
                key={s.word}
                type="button"
                aria-pressed={on}
                title={`${SOURCE_HINT[s.source]}${s.files ? ` · ${s.files} file${s.files === 1 ? "" : "s"}` : ""}`}
                onClick={() => toggle(s.word)}
                className={cn(
                  "inline-flex max-w-full items-center gap-1.5 rounded-md border px-2 py-1 text-[12px] transition-colors",
                  on
                    ? "border-brand/50 bg-brand/15 text-foreground"
                    : "border-border text-muted-foreground hover:border-foreground-3 hover:text-foreground"
                )}
              >
                {on ? (
                  <IconX className="size-3 flex-none text-brand-hover" aria-hidden />
                ) : (
                  <IconPlus className="size-3 flex-none" aria-hidden />
                )}
                <span className="truncate font-mono">{s.word}</span>
                {s.files > 0 && (
                  <span className="font-mono text-[10px] text-foreground-3">{s.files}</span>
                )}
              </button>
            );
          })}
          {list.length > 14 && (
            <button
              type="button"
              onClick={() => setAll((v) => !v)}
              className="px-1 text-[12px] font-medium text-brand-hover hover:underline"
            >
              {all ? "Fewer" : `${list.length - 14} more`}
            </button>
          )}
        </div>
      )}
      <form
        className="flex gap-1.5"
        onSubmit={(event) => {
          event.preventDefault();
          add();
        }}
      >
        <Input
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="Add a word"
          className="h-8 text-[12.5px]"
          maxLength={60}
        />
        <Button type="submit" size="sm" variant="outline" className="h-8" disabled={!draft.trim()}>
          Add
        </Button>
      </form>
    </section>
  );
}

const KIND_ORDER = { full: 0, forced: 1, sdh: 2, signs: 3, commentary: 4 } as const;

function RemoveSection({
  groups,
  remove,
  onRemove,
  loading,
}: {
  groups: SubtitleGroup[];
  remove: string[];
  onRemove: (keys: string[]) => void;
  loading: boolean;
}) {
  const sorted = [...groups].sort(
    (a, b) =>
      b.files - a.files ||
      a.language.localeCompare(b.language) ||
      KIND_ORDER[a.kind] - KIND_ORDER[b.kind]
  );
  const removing = groups.filter((g) => remove.includes(g.key));
  return (
    <section className="flex flex-col gap-2">
      <SectionTitle
        hint={removing.length ? `${removing.reduce((n, g) => n + g.tracks, 0)} tracks` : null}
      >
        Remove subtitles
      </SectionTitle>
      {loading ? (
        <Skeleton className="h-20 w-full" />
      ) : groups.length === 0 ? (
        <p className="text-[12px] text-muted-foreground italic">These files have no subtitles.</p>
      ) : (
        <ul className="flex flex-col overflow-hidden rounded-lg border border-border">
          {sorted.map((group) => {
            const on = remove.includes(group.key);
            return (
              <li key={group.key} className="border-b border-border/70 last:border-b-0">
                <label
                  className={cn(
                    "flex cursor-pointer items-center gap-2.5 px-3 py-2 text-[12.5px] transition-colors",
                    on ? "bg-rose-500/8" : "hover:bg-accent"
                  )}
                >
                  <Checkbox
                    checked={on}
                    onCheckedChange={(value) =>
                      onRemove(
                        value ? [...remove, group.key] : remove.filter((k) => k !== group.key)
                      )
                    }
                  />
                  <span
                    className={cn(
                      "min-w-0 flex-1 truncate",
                      on ? "text-rose-200" : "text-foreground"
                    )}
                  >
                    {group.language}
                    {group.kind !== "full" && (
                      <span className="ml-1.5 text-foreground-3">· {group.kind_label}</span>
                    )}
                  </span>
                  {group.default_tracks > 0 && (
                    <span
                      title="Players pick this subtitle by default"
                      className="flex-none rounded border border-brand/40 bg-brand/12 px-1 font-mono text-[9.5px] leading-[14px] text-brand-foreground"
                    >
                      default
                    </span>
                  )}
                  <span className="flex-none font-mono text-[10.5px] text-foreground-3">
                    {group.files} file{group.files === 1 ? "" : "s"}
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
      )}
      <p className="text-[11px] leading-snug text-foreground-3">
        Removing a track rewrites the file. The original is kept in Backups. Fonts and chapters
        always stay.
      </p>
    </section>
  );
}

function ReplaceSection({
  rules,
  onRules,
}: {
  rules: ReplaceRule[];
  onRules: (rules: ReplaceRule[]) => void;
}) {
  const [open, setOpen] = useState(rules.length > 0);
  const update = (index: number, change: Partial<ReplaceRule>) =>
    onRules(rules.map((rule, i) => (i === index ? { ...rule, ...change } : rule)));
  return (
    <section className="flex flex-col gap-2">
      <button
        type="button"
        onClick={() => {
          setOpen((v) => !v);
          if (!rules.length) onRules([{ find: "", replace: "", regex: false }]);
        }}
        className="flex items-center justify-between text-left"
        aria-expanded={open}
      >
        <SectionTitle>Find and replace</SectionTitle>
        <span className="text-[11px] text-brand-hover">{open ? "Hide" : "Show"}</span>
      </button>
      {open && (
        <>
          <p className="-mt-1 text-[11px] leading-snug text-foreground-3">
            Runs on the new names, in order. Leave “with” empty to delete the text.
          </p>
          {rules.map((rule, index) => (
            <div key={index} className="flex flex-col gap-1.5 rounded-lg border border-border p-2">
              <div className="flex items-center gap-1.5">
                <Input
                  value={rule.find}
                  onChange={(event) => update(index, { find: event.target.value })}
                  placeholder="Find"
                  className="h-8 font-mono text-[12px]"
                  maxLength={200}
                />
                <IconArrowRight className="size-3.5 flex-none text-foreground-3" aria-hidden />
                <Input
                  value={rule.replace}
                  onChange={(event) => update(index, { replace: event.target.value })}
                  placeholder="with"
                  className="h-8 font-mono text-[12px]"
                  maxLength={200}
                />
                <button
                  type="button"
                  aria-label="Remove this rule"
                  onClick={() => onRules(rules.filter((_, i) => i !== index))}
                  className="grid size-7 flex-none place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
                >
                  <IconTrash className="size-3.5" />
                </button>
              </div>
              <label className="flex items-center gap-2 text-[11.5px] text-foreground-3">
                <Checkbox
                  checked={rule.regex}
                  onCheckedChange={(value) => update(index, { regex: Boolean(value) })}
                />
                Pattern (regular expression)
              </label>
            </div>
          ))}
          {rules.length < 5 && (
            <Button
              size="sm"
              variant="outline"
              className="h-7 self-start text-[12px]"
              onClick={() => onRules([...rules, { find: "", replace: "", regex: false }])}
            >
              <IconPlus className="size-3.5" />
              Add a rule
            </Button>
          )}
        </>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ preview

function LastEditStrip({
  job,
  onUndo,
  undoing,
}: {
  job: EditJob;
  onUndo: () => void;
  undoing: boolean;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-border bg-well px-5 py-2.5 text-[12px]">
      <IconClockHour4 className="size-4 flex-none text-muted-foreground" aria-hidden />
      <span className="min-w-0 flex-1 text-foreground-2">
        Last edit of this title: {job.summary ?? `${job.done} files`}{" "}
        <span className="text-foreground-3">
          {timeAgo(job.finished_at ?? job.started_at)}
          {job.actor ? ` · ${job.actor}` : ""}
        </span>
      </span>
      <Button
        size="sm"
        variant="outline"
        className="h-7 text-[12px]"
        onClick={onUndo}
        disabled={undoing}
      >
        <IconArrowBackUp className="size-3.5" />
        Undo it
      </Button>
    </div>
  );
}

function PreviewPane({
  preview,
  error,
  settling,
  codes,
  onRename,
  onRemove,
  onRetry,
}: {
  preview: EditPreview | null;
  error: string | null;
  settling: boolean;
  codes: Record<string, string>;
  onRename: (path: string, key: string, name: string | null | undefined) => void;
  onRemove: (path: string, key: string, value: boolean | undefined) => void;
  onRetry: () => void;
}) {
  const [everything, setEverything] = useState(false);
  if (error && !preview) {
    return (
      <div className="m-5 flex flex-col items-start gap-2 rounded-lg border border-rose-500/30 bg-rose-500/8 px-4 py-3">
        <p className="text-[12.5px] text-rose-200">{error}</p>
        <Button size="sm" variant="outline" className="h-7 text-[12px]" onClick={onRetry}>
          <IconRefresh className="size-3.5" />
          Try again
        </Button>
      </div>
    );
  }
  if (!preview) {
    return (
      <div className="flex flex-col gap-3 px-5 py-4">
        <p className="flex items-center gap-2 text-[12.5px] text-muted-foreground">
          <IconLoader2 className="size-4 animate-spin" />
          Reading the files on the media server…
        </p>
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-24 w-full" />
        ))}
      </div>
    );
  }
  const t = preview.totals;
  const changing = preview.files.filter((f) => f.action !== "none" || f.blocked);
  const unchanged = preview.files.length - changing.length;
  const visible = everything ? preview.files : changing;

  return (
    <div
      className={cn("flex flex-col gap-3 px-5 py-4 transition-opacity", settling && "opacity-60")}
    >
      {preview.test_mode && (
        <p className="flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/8 px-3 py-2 text-[12px] text-amber-100">
          <IconFlask className="mt-px size-4 flex-none text-amber-300" aria-hidden />
          Test mode is on: Apply rehearses every step and writes nothing.
        </p>
      )}
      {preview.blocker && (
        <p className="flex items-start gap-2 rounded-lg border border-rose-500/30 bg-rose-500/8 px-3 py-2 text-[12px] text-rose-100">
          <IconAlertTriangle className="mt-px size-4 flex-none text-rose-300" aria-hidden />
          {preview.blocker}
        </p>
      )}

      <div className="flex flex-wrap items-end justify-between gap-x-4 gap-y-2">
        <div>
          <p className="font-display text-[15px] font-semibold text-foreground">
            {t.changed_files === 0
              ? "Nothing would change"
              : `${t.changed_files} of ${t.files} file${t.files === 1 ? "" : "s"} change`}
            {settling && (
              <IconLoader2 className="ml-2 inline size-3.5 animate-spin text-muted-foreground" />
            )}
          </p>
          <p className="mt-0.5 flex flex-wrap gap-x-3 text-[12px] text-foreground-3">
            {t.renames > 0 && <span>{t.renames} names</span>}
            {t.title_changes > 0 && <span>{t.title_changes} file titles</span>}
            {t.removals > 0 && (
              <span className="text-rose-300">{t.removals} subtitles removed</span>
            )}
            {t.blocked > 0 && <span className="text-amber-300">{t.blocked} can’t be edited</span>}
          </p>
        </div>
        <label className="flex items-center gap-2 text-[12px] text-foreground-3">
          <Checkbox
            checked={everything}
            onCheckedChange={(value) => setEverything(Boolean(value))}
          />
          Show every track
        </label>
      </div>

      {t.remux_files > 0 ? (
        <p className="rounded-lg border border-border bg-well px-3 py-2 text-[12px] leading-snug text-foreground-2">
          <span className="font-medium text-foreground">
            {t.remux_files} file{t.remux_files === 1 ? "" : "s"} rewritten
          </span>{" "}
          · {formatBytes(t.remux_bytes)} · {duration(t.remux_seconds)}. The originals are kept in
          Backups until retention removes them
          {preview.free_bytes !== null ? ` (${formatBytes(preview.free_bytes)} free)` : ""}.
          {t.propedit_files > 0 && ` The other ${t.propedit_files} are edited in place in seconds.`}
        </p>
      ) : t.propedit_files > 0 ? (
        <p className="text-[12px] text-foreground-3">
          Names only: edited in place, a few seconds for all of them.
        </p>
      ) : null}

      <ul className="flex flex-col gap-2">
        {visible.map((file) => (
          <FileCard
            key={file.path}
            file={file}
            code={codes[file.path]}
            everything={everything}
            onRename={(key, name) => onRename(file.path, key, name)}
            onRemove={(key, value) => onRemove(file.path, key, value)}
          />
        ))}
      </ul>
      {!everything && unchanged > 0 && (
        <p className="text-[12px] text-foreground-3">
          {unchanged} file{unchanged === 1 ? "" : "s"} would not change.
        </p>
      )}
    </div>
  );
}

/** "under a minute", "about 4 min", "about 1.5 h". */
function duration(seconds: number): string {
  if (seconds < 60) return "under a minute";
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? `about ${minutes} min` : `about ${(minutes / 60).toFixed(1)} h`;
}

const ACTION_TAG: Record<EditFile["action"], { text: string; tone: string }> = {
  none: { text: "No change", tone: "border-border text-foreground-3" },
  propedit: { text: "Names only", tone: "border-sky-400/35 bg-sky-400/10 text-sky-200" },
  remux: { text: "Rewrite", tone: "border-amber-500/40 bg-amber-500/12 text-amber-200" },
};

function FileCard({
  file,
  code,
  everything,
  onRename,
  onRemove,
}: {
  file: EditFile;
  code?: string;
  everything: boolean;
  onRename: (key: string, name: string | null | undefined) => void;
  onRemove: (key: string, value: boolean | undefined) => void;
}) {
  const tracks = everything
    ? file.tracks
    : file.tracks.filter((t) => t.changed || t.remove || t.overridden);
  const tag = ACTION_TAG[file.action];
  return (
    <li className="overflow-hidden rounded-lg border border-border bg-card">
      <div className="flex items-center gap-2.5 border-b border-border/70 px-3 py-2">
        {code && (
          <span className="flex-none font-mono text-[11.5px] font-semibold text-brand-hover">
            {code}
          </span>
        )}
        <span className="min-w-0 flex-1 truncate text-[12px] text-foreground-2" title={file.name}>
          {file.name}
        </span>
        {file.blocked ? (
          <span className="flex-none rounded border border-amber-500/40 bg-amber-500/12 px-1.5 font-mono text-[10px] leading-[16px] text-amber-200">
            Can’t edit
          </span>
        ) : (
          <span
            title={
              file.action === "remux"
                ? file.why === "linked"
                  ? "A backup shares this file’s data, so it is rewritten rather than edited in place."
                  : "Removing a track writes a new file; the original is kept in Backups."
                : undefined
            }
            className={cn(
              "flex-none rounded border px-1.5 font-mono text-[10px] leading-[16px]",
              tag.tone
            )}
          >
            {tag.text}
          </span>
        )}
      </div>
      {file.blocked ? (
        <p className="px-3 py-2 text-[12px] text-amber-200/90">{file.blocked}</p>
      ) : (
        <div className="flex flex-col py-1">
          {(file.title.changed || everything) && (
            <NameRow
              icon={<IconFileText className="size-4 flex-none text-muted-foreground" aria-hidden />}
              meta="File title"
              oldName={file.title.old}
              newName={file.title.new}
              changed={file.title.changed}
            />
          )}
          {tracks.map((track) => (
            <TrackRow
              key={track.key}
              track={track}
              onRename={(name) => onRename(track.key, name)}
              onRemove={(value) => onRemove(track.key, value)}
            />
          ))}
          {tracks.length === 0 && !file.title.changed && (
            <p className="px-3 py-1.5 text-[12px] text-foreground-3">No track changes.</p>
          )}
        </div>
      )}
    </li>
  );
}

const TRACK_ICON = {
  video: IconMovie,
  audio: IconVolume,
  subtitles: IconBadgeCc,
  other: IconMovie,
} as const;

function trackMeta(track: EditTrack): string {
  return [
    track.language_name ?? (track.type === "video" ? null : "Unknown language"),
    track.type === "audio" ? channelsLabel(track.channels) : null,
    track.format,
    track.forced ? "Forced" : null,
    track.default ? "Default" : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

function TrackRow({
  track,
  onRename,
  onRemove,
}: {
  track: EditTrack;
  onRename: (name: string | null | undefined) => void;
  onRemove: (value: boolean | undefined) => void;
}) {
  const Icon = TRACK_ICON[track.type] ?? IconMovie;
  return (
    <NameRow
      icon={<Icon className="size-4 flex-none text-muted-foreground" aria-hidden />}
      meta={trackMeta(track)}
      oldName={track.old_name}
      newName={track.new_name}
      changed={track.changed}
      removed={track.remove}
      overridden={track.overridden}
      onRename={track.type === "other" ? undefined : onRename}
      onRemove={track.type === "subtitles" ? onRemove : undefined}
    />
  );
}

function NoName() {
  return <span className="text-foreground-3 italic">no name</span>;
}

function NameRow({
  icon,
  meta,
  oldName,
  newName,
  changed,
  removed,
  overridden,
  onRename,
  onRemove,
}: {
  icon: React.ReactNode;
  meta: string;
  oldName: string | null;
  newName: string | null;
  changed: boolean;
  removed?: boolean;
  overridden?: boolean;
  onRename?: (name: string | null | undefined) => void;
  onRemove?: (value: boolean | undefined) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(newName ?? "");
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (editing) input.current?.focus();
  }, [editing]);

  return (
    <div
      className={cn(
        "group/row grid grid-cols-[20px_minmax(0,1fr)] items-start gap-x-2 gap-y-0.5 px-3 py-1.5 sm:grid-cols-[20px_150px_minmax(0,1fr)_auto]",
        removed && "bg-rose-500/[0.06]"
      )}
    >
      <span className="mt-0.5">{icon}</span>
      <span className="mt-px truncate text-[11.5px] text-foreground-3 sm:text-[12px]" title={meta}>
        {meta}
      </span>
      <div className="col-start-2 min-w-0 text-[12.5px] sm:col-start-3">
        {editing ? (
          <form
            className="flex items-center gap-1.5"
            onSubmit={(event) => {
              event.preventDefault();
              onRename?.(draft.trim() || null);
              setEditing(false);
            }}
          >
            <Input
              ref={input}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  event.stopPropagation();
                  setEditing(false);
                }
              }}
              placeholder="No name"
              className="h-7 text-[12.5px]"
              maxLength={200}
            />
            <Button type="submit" size="sm" className="h-7 px-2 text-[12px]">
              Set
            </Button>
          </form>
        ) : removed ? (
          <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <span className="break-words text-rose-200/80 line-through decoration-rose-300/60">
              {oldName ?? "no name"}
            </span>
            <span className="rounded border border-rose-500/40 bg-rose-500/12 px-1 font-mono text-[9.5px] leading-[14px] text-rose-200">
              removed
            </span>
          </span>
        ) : changed ? (
          <span className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
            <span className="break-words text-foreground-3 line-through decoration-foreground-3/60">
              {oldName ?? "no name"}
            </span>
            <IconArrowRight className="size-3 flex-none self-center text-brand-hover" aria-hidden />
            <span className="font-medium break-words text-foreground">{newName ?? <NoName />}</span>
            {overridden && <span className="font-mono text-[9.5px] text-sky-300">by hand</span>}
          </span>
        ) : (
          <span className="break-words text-foreground-2">{oldName ?? <NoName />}</span>
        )}
      </div>
      {!editing && (onRename || onRemove) && (
        <div className="col-start-2 flex items-center gap-1 sm:col-start-4 sm:row-start-1 pointer-fine:opacity-0 pointer-fine:group-hover/row:opacity-100 pointer-fine:focus-within:opacity-100">
          {onRename && !removed && (
            <button
              type="button"
              onClick={() => {
                setDraft(newName ?? "");
                setEditing(true);
              }}
              className="inline-flex h-6 items-center gap-1 rounded px-1.5 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              <IconPencil className="size-3" />
              Name
            </button>
          )}
          {onRemove && (
            <button
              type="button"
              onClick={() => onRemove(!removed)}
              className={cn(
                "inline-flex h-6 items-center gap-1 rounded px-1.5 text-[11px] hover:bg-accent",
                removed ? "text-foreground" : "text-muted-foreground hover:text-rose-200"
              )}
            >
              {removed ? <IconArrowBackUp className="size-3" /> : <IconTrash className="size-3" />}
              {removed ? "Keep" : "Remove"}
            </button>
          )}
          {overridden && onRename && (
            <button
              type="button"
              onClick={() => {
                onRename(undefined);
                onRemove?.(undefined);
              }}
              className="inline-flex h-6 items-center rounded px-1.5 text-[11px] text-sky-300 hover:bg-accent"
            >
              Reset
            </button>
          )}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ footer

function Footer({
  preview,
  ready,
  canApply,
  confirming,
  starting,
  onCancel,
  onApply,
}: {
  preview: EditPreview | null;
  ready: boolean;
  canApply: boolean;
  confirming: boolean;
  starting: boolean;
  onCancel: () => void;
  onApply: () => void;
}) {
  const t = preview?.totals;
  const files = t?.changed_files ?? 0;
  const verb = preview?.test_mode ? "Rehearse" : "Apply to";
  return (
    <div className="flex flex-none flex-col gap-2 border-t border-border bg-well px-5 py-3 sm:flex-row sm:items-center">
      {confirming && t ? (
        <p className="flex-1 text-[12.5px] leading-snug text-amber-100">
          <IconAlertTriangle className="mr-1.5 inline size-4 text-amber-300" aria-hidden />
          Rewrites {t.remux_files} file{t.remux_files === 1 ? "" : "s"} (
          {formatBytes(t.remux_bytes)}, about {duration(t.remux_seconds)}). Each original is kept in
          Backups, and syncs into this title wait until it finishes.
        </p>
      ) : (
        <p className="flex-1 text-[12px] text-foreground-3">
          {!preview
            ? "Reading the files…"
            : preview.blocker
              ? "Apply is not available right now."
              : files
                ? `Every file is checked again just before it is edited.`
                : "Change a choice on the left to see what would happen."}
        </p>
      )}
      <div className="flex flex-none justify-end gap-2">
        <Button variant="outline" size="sm" onClick={onCancel}>
          {confirming ? "Back" : "Cancel"}
        </Button>
        <Button size="sm" disabled={!canApply || starting || !ready} onClick={onApply}>
          {starting && <IconLoader2 className="size-3.5 animate-spin" />}
          {confirming
            ? `Rewrite ${t?.remux_files ?? 0} file${t?.remux_files === 1 ? "" : "s"}`
            : files
              ? `${verb} ${files} file${files === 1 ? "" : "s"}`
              : preview?.test_mode
                ? "Rehearse"
                : "Apply"}
        </Button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ the job

const STATUS_ICON = {
  waiting: { Icon: IconClockHour4, tone: "text-foreground-3" },
  running: { Icon: IconLoader2, tone: "text-brand-hover animate-spin" },
  done: { Icon: IconCircleCheck, tone: "text-emerald-300" },
  rehearsed: { Icon: IconFlask, tone: "text-amber-300" },
  skipped: { Icon: IconAlertTriangle, tone: "text-amber-300" },
  failed: { Icon: IconCircleX, tone: "text-rose-300" },
} as const;

function JobView({
  job,
  codes,
  onUndo,
  undoing,
  onBack,
  onClose,
}: {
  job: EditJob | null;
  codes: Record<string, string>;
  onUndo: (id: string) => void;
  undoing: boolean;
  onBack: () => void;
  onClose: () => void;
}) {
  if (!job) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[12.5px] text-muted-foreground">
        <IconLoader2 className="size-4 animate-spin" />
        Starting…
      </div>
    );
  }
  const running = job.status === "running";
  const finished = job.done + job.failed + job.skipped;
  const share = job.total
    ? (finished + (job.current ? job.current.progress / 100 : 0)) / job.total
    : 0;
  const undoJob = job.kind === "undo";
  const ordered = running
    ? job.files
    : [...job.files].sort((a, b) => rank(a.status) - rank(b.status));

  const box = running
    ? "border-border bg-elevated"
    : job.status === "done"
      ? "border-emerald-500/30 bg-emerald-500/8"
      : "border-amber-500/35 bg-amber-500/8";

  return (
    <>
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        <section className={cn("rounded-lg border px-4 py-3", box)}>
          <p className="flex items-center gap-2 font-display text-[14.5px] font-semibold text-foreground">
            {running ? (
              <IconLoader2 className="size-[18px] animate-spin text-brand-hover" />
            ) : job.status === "done" ? (
              <IconCircleCheck className="size-[18px] text-emerald-300" />
            ) : (
              <IconAlertTriangle className="size-[18px] text-amber-300" />
            )}
            {running
              ? `${undoJob ? "Putting back" : job.dry_run ? "Rehearsing" : "Editing"} ${Math.min(finished + 1, job.total)} of ${job.total}`
              : job.summary}
          </p>
          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-foreground/[0.07]">
            <div
              className={cn(
                "h-full rounded-full transition-[width] duration-500",
                job.failed ? "bg-amber-400" : "bg-brand"
              )}
              style={{ width: `${Math.round(share * 100)}%` }}
            />
          </div>
          {running && (
            <p className="mt-2 text-[12px] text-foreground-3">
              You can close this window. The edit carries on, and Explore tells you when it ends.
            </p>
          )}
          {!running && job.undone_by && (
            <p className="mt-2 text-[12px] text-foreground-3">This edit has been undone.</p>
          )}
        </section>

        <ul className="mt-4 flex flex-col divide-y divide-border/60 rounded-lg border border-border">
          {ordered.map((file) => {
            const meta = STATUS_ICON[file.status];
            const current = running && job.current?.path === file.path;
            return (
              <li key={file.path} className="flex flex-col gap-1 px-3 py-2">
                <div className="flex items-center gap-2.5">
                  <meta.Icon className={cn("size-4 flex-none", meta.tone)} aria-hidden />
                  {codes[file.path] && (
                    <span className="flex-none font-mono text-[11.5px] font-semibold text-brand-hover">
                      {codes[file.path]}
                    </span>
                  )}
                  <span
                    className="min-w-0 flex-1 truncate text-[12px] text-foreground-2"
                    title={file.name}
                  >
                    {file.name}
                  </span>
                  {current && file.action === "remux" && (
                    <span className="flex-none font-mono text-[11px] text-foreground-3">
                      {job.current?.progress ?? 0}%
                    </span>
                  )}
                </div>
                {file.message && (
                  <p
                    className={cn(
                      "pl-[26px] text-[11.5px] leading-snug",
                      file.status === "failed"
                        ? "text-rose-200"
                        : file.status === "skipped"
                          ? "text-amber-200"
                          : "text-foreground-3"
                    )}
                  >
                    {file.message}
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      </div>
      <div className="flex flex-none flex-wrap items-center justify-end gap-2 border-t border-border bg-well px-5 py-3">
        {!running && job.can_undo && (
          <Button variant="outline" size="sm" onClick={() => onUndo(job.id)} disabled={undoing}>
            {undoing ? (
              <IconLoader2 className="size-3.5 animate-spin" />
            ) : (
              <IconArrowBackUp className="size-3.5" />
            )}
            Undo this edit
          </Button>
        )}
        {!running && (
          <Button variant="outline" size="sm" onClick={onBack}>
            Edit again
          </Button>
        )}
        <Button size="sm" onClick={onClose}>
          Close
        </Button>
      </div>
    </>
  );
}

function rank(status: EditJob["files"][number]["status"]): number {
  return { failed: 0, skipped: 1, running: 2, waiting: 3, rehearsed: 4, done: 5 }[status];
}
