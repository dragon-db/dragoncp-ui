import { useEffect, useRef, useState, type FormEvent } from "react";
import { Dialog } from "@base-ui/react/dialog";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  IconAlertTriangle,
  IconCheck,
  IconFlask,
  IconInfoCircle,
  IconRefresh,
  IconX,
} from "@tabler/icons-react";
import { useFilesJob, useFilesRun, useFilesStop } from "@/hooks/useLocalFiles";
import api from "@/lib/api";
import { errorText } from "@/lib/api-error";
import type {
  FileEntry,
  FileJob,
  FileJobStep,
  FileLibrary,
  FilePlan,
  FileRequest,
  FileStep,
} from "@/lib/local-files-types";
import { cn } from "@/lib/utils";
import { sizeText } from "./vocab";

/**
 * The pop-up behind Explore's Local view: name a thing, read what will happen,
 * then watch it run. A bottom sheet on a phone.
 *
 * Nothing on the media server changes before the review step's button is
 * pressed, and the server works the plan out again at that moment: it runs
 * only if it is still exactly what this pop-up showed.
 */

export type FilesPopState =
  | { kind: "name"; action: "rename"; library: FileLibrary; entry: FileEntry }
  | { kind: "name"; action: "mkdir"; library: FileLibrary; path: string; where: string }
  | { kind: "review"; request: FileRequest }
  | { kind: "job"; jobId: string };

interface Props {
  pop: FilesPopState | null;
  onChange: (pop: FilesPopState | null) => void;
  /** A run began: the list behind the pop-up is about to be out of date. */
  onStarted: (job: FileJob) => void;
}

const DO_IT: Record<FileRequest["action"], string> = {
  rename: "Rename",
  move: "Move",
  copy: "Copy",
  merge: "Merge",
  mkdir: "Make the folder",
  delete: "Move to Backups",
};

/** The heading over the warnings: what the admin is about to do, in a word. */
const BEFORE: Record<FileRequest["action"], string> = {
  rename: "Read this before you rename",
  move: "Read this before you move",
  copy: "Read this before you copy",
  merge: "Read this before you merge",
  mkdir: "Read this first",
  delete: "Read this before you delete",
};

const RUNNING: Record<FileRequest["action"], string> = {
  rename: "Renaming",
  move: "Moving",
  copy: "Copying",
  merge: "Merging",
  mkdir: "Making the folder",
  delete: "Deleting from the media server",
};

function count(number: number, word: string) {
  return `${number} ${word}${number === 1 ? "" : "s"}`;
}

/* ------------------------------------------------------------ type a name */

function NameStep({
  pop,
  onChange,
}: {
  pop: Extract<FilesPopState, { kind: "name" }>;
  onChange: Props["onChange"];
}) {
  const renaming = pop.action === "rename";
  const before = renaming ? pop.entry.name : "";
  const [name, setName] = useState(before);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const input = inputRef.current;
    if (!input) return;
    input.focus();
    // A file keeps its ending, so only the part before it starts selected.
    const dot = renaming && pop.entry.kind === "file" ? before.lastIndexOf(".") : -1;
    input.setSelectionRange(0, dot > 0 ? dot : before.length);
  }, [before, pop, renaming]);

  const trimmed = name.trim();
  const problem = trimmed.includes("/")
    ? "A name cannot contain a slash."
    : name !== trimmed && trimmed
      ? "A name cannot start or end with a space."
      : "";
  const ready = Boolean(trimmed) && !problem && trimmed !== before;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    onChange({
      kind: "review",
      request: renaming
        ? { action: "rename", library: pop.library, item: pop.entry.path, new_name: trimmed }
        : { action: "mkdir", library: pop.library, path: pop.path, new_name: trimmed },
    });
  };

  return (
    <form className="fm-form" onSubmit={submit}>
      <div className="pop-body">
        <div>
          <Dialog.Title render={<h2 />}>
            {renaming ? `Rename “${before}”` : "New folder"}
          </Dialog.Title>
          <p className="sub">
            {renaming
              ? pop.entry.video
                ? "Subtitles, artwork and .nfo files with the same name are renamed with it."
                : "Only the name changes. What is inside stays as it is."
              : `In ${pop.where}`}
          </p>
        </div>
        <div className="gate">
          <label htmlFor="fm-name">{renaming ? "New name" : "Folder name"}</label>
          <input
            ref={inputRef}
            id="fm-name"
            enterKeyHint="next"
            className={cn("field", problem && "bad")}
            autoComplete="off"
            spellCheck={false}
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
          {problem && (
            <p className="err" role="alert">
              {problem}
            </p>
          )}
        </div>
      </div>
      <div className="pop-foot">
        <div className="foot-row">
          <p className="fine">Next you see exactly what will change. Nothing has changed yet.</p>
          <span className="fm-acts">
            <button type="button" className="btn quiet" onClick={() => onChange(null)}>
              Cancel
            </button>
            <button type="submit" className="btn primary" disabled={!ready}>
              Review
            </button>
          </span>
        </div>
      </div>
    </form>
  );
}

/* ------------------------------------------------------------ the review */

function stepWords(plan: FilePlan, step: FileStep): string {
  const folder = step.to?.text.split(" / ").slice(0, -1).join(" / ") ?? "";
  switch (plan.action) {
    case "rename":
      return `Becomes “${step.to?.text.split(" / ").pop() ?? ""}”.`;
    case "mkdir":
      return `Made in ${folder}.`;
    case "move":
      return step.across
        ? `Copied to ${folder}, checked, then removed from here.`
        : `Goes to ${folder}.`;
    case "copy":
      return `A copy goes to ${folder}. The original stays.`;
    case "merge":
      return `${count(step.files, "file")} ${step.files === 1 ? "moves" : "move"} into ${
        step.to?.text ?? ""
      }.`;
    case "delete": {
      if (step.mode === "backup") {
        const kept = step.kept ?? { restorable: step.files, aside: 0 };
        const aside = kept.aside
          ? ` ${count(kept.aside, "other file")} ${kept.aside === 1 ? "is" : "are"} kept in the Backups folder only.`
          : "";
        if (step.kind !== "folder") {
          return kept.restorable
            ? "Leaves the library and is kept in Backups, where it can be put back."
            : "Leaves the library and is kept in the Backups folder only.";
        }
        return `The folder leaves the library. ${count(kept.restorable, "file")} can be put back from Backups.${aside}`;
      }
      if (!plan.for_good) return "Removed.";
      return step.kind === "folder"
        ? `The folder and ${count(step.files, "file")} in it are removed for good.`
        : "Removed for good.";
    }
  }
}

/** Backups or for good: the one choice a delete has. Each side is reviewed afresh. */
function DeleteChoice({
  request,
  plan,
  onChange,
}: {
  request: Extract<FileRequest, { action: "delete" }>;
  plan: FilePlan;
  onChange: Props["onChange"];
}) {
  const forGood = Boolean(plan.for_good);
  const choose = (next: boolean) => {
    if (next === forGood) return;
    const rest = { action: request.action, library: request.library, items: request.items };
    onChange({ kind: "review", request: next ? { ...rest, for_good: true } : rest });
  };
  return (
    <div className="fm-choice" role="group" aria-label="What happens to the files">
      <button type="button" aria-pressed={!forGood} onClick={() => choose(false)}>
        <b>Move to Backups</b>
        <span>
          {plan.backups && !plan.backups.ready
            ? "Not available: no Backups folder to keep it in."
            : "The review lists what you can restore."}
        </span>
      </button>
      <button type="button" aria-pressed={forGood} className="risky" onClick={() => choose(true)}>
        <b>Delete for good</b>
        <span>Nothing is kept. Cannot be undone.</span>
      </button>
    </div>
  );
}

function ReviewStep({
  request,
  onChange,
  onStarted,
}: {
  request: FileRequest;
  onChange: Props["onChange"];
  onStarted: Props["onStarted"];
}) {
  const review = useQuery({
    queryKey: ["local-files-review", request],
    queryFn: async () =>
      (await api.post<{ plan: FilePlan }>("/file-manager/review", request)).data.plan,
    gcTime: 0,
    staleTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const run = useFilesRun();
  const [typed, setTyped] = useState("");
  const [password, setPassword] = useState("");
  const [refused, setRefused] = useState<{ text: string; password?: boolean } | null>(null);

  if (review.isError) {
    return (
      <>
        <div className="pop-body">
          <div>
            <Dialog.Title render={<h2 />}>That cannot be done</Dialog.Title>
            <p className="sub">{errorText(review.error, "The server did not answer.")}</p>
          </div>
        </div>
        <div className="pop-foot">
          <div className="foot-row">
            <p className="fine">Nothing was changed.</p>
            <button type="button" className="btn" onClick={() => onChange(null)}>
              Close
            </button>
          </div>
        </div>
      </>
    );
  }

  const plan = review.data;
  if (!plan) {
    return (
      <div className="pop-body">
        <div>
          <Dialog.Title render={<h2 />}>Checking the disk</Dialog.Title>
          <p className="sub">Reading the files and checking that no sync is using them.</p>
        </div>
        <p className="loading" role="status">
          <IconRefresh className="ico spin" aria-hidden />
          Working out what would change…
        </p>
      </div>
    );
  }

  const forGood = Boolean(plan.for_good);
  const wanted = plan.confirm.typed;
  const can = !plan.stop && plan.totals.ready > 0;
  const typedOk = !wanted || typed.trim().toLowerCase() === wanted.toLowerCase();
  const ready = can && typedOk && (!plan.confirm.password || password.length > 0) && !run.isPending;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    setRefused(null);
    run.mutate(
      {
        ...request,
        seen: plan.seen,
        ...(wanted ? { typed } : {}),
        ...(plan.confirm.password ? { password } : {}),
      },
      {
        onSuccess: onStarted,
        onError: (error) => {
          const code = (error as { response?: { data?: { code?: string } } })?.response?.data?.code;
          const wrong = code === "INVALID_CREDENTIALS" || code === "PASSWORD_NEEDED";
          setRefused({
            text: errorText(error, "The server did not answer. Nothing was changed."),
            password: wrong,
          });
          if (wrong) setPassword("");
          // The disk moved on since this was shown: show it as it is now.
          if (code === "REVIEW_CHANGED") review.refetch();
        },
      }
    );
  };

  const button = run.isPending
    ? "Starting…"
    : plan.rehearsal
      ? "Run the rehearsal"
      : forGood
        ? "Delete for good"
        : DO_IT[plan.action];
  const warns = can ? plan.warnings.filter((warning) => warning.level === "warn") : [];
  const notes = can ? plan.warnings.filter((warning) => warning.level !== "warn") : [];

  return (
    <form className="fm-form" onSubmit={submit}>
      <div className="pop-body">
        <div>
          <Dialog.Title render={<h2 />}>{plan.title}</Dialog.Title>
          <p className="sub">
            {plan.stop
              ? plan.stop
              : can
                ? `${count(plan.totals.ready, "step")} ready${
                    plan.totals.files
                      ? `: ${count(plan.totals.files, "file")}, ${sizeText(plan.totals.bytes)}`
                      : ""
                  }.${plan.totals.blocked ? ` ${plan.totals.blocked} left alone.` : ""}`
                : "None of this can be done right now."}
          </p>
        </div>

        {plan.rehearsal && (
          <p className="testnote">
            <IconFlask className="ico" aria-hidden />
            Test mode: this is a rehearsal. Every check runs and nothing on the media server is
            touched.
          </p>
        )}

        {request.action === "delete" && (
          <DeleteChoice request={request} plan={plan} onChange={onChange} />
        )}

        {(warns.length > 0 || (can && wanted)) && (
          <section className={cn("fm-warn", forGood && "grave")} aria-labelledby="fm-warn-head">
            <h3 id="fm-warn-head">
              <IconAlertTriangle className="ico" aria-hidden />
              {BEFORE[plan.action]}
            </h3>
            <ul>
              {warns.map((warning) => (
                <li key={warning.kind}>
                  <b>{warning.title}</b>
                  <span>{warning.text}</span>
                </li>
              ))}
            </ul>
            {can && wanted && (
              <div className="gate">
                <label htmlFor="fm-typed">
                  Type <code>{wanted}</code> to confirm
                </label>
                <input
                  id="fm-typed"
                  className={cn("field", typedOk && typed && "match")}
                  autoComplete="off"
                  spellCheck={false}
                  value={typed}
                  onChange={(event) => setTyped(event.target.value)}
                />
              </div>
            )}
          </section>
        )}

        <div>
          <h3>Planned changes</h3>
          <ul className="what">
            {plan.steps.map((step) => {
              const blocked = step.state === "blocked";
              return (
                <li key={step.key} className={cn(blocked && "stopped halted")}>
                  <b>{step.label}</b>
                  <span className="does">
                    {blocked ? step.why : stepWords(plan, step)}
                    {!blocked && step.notes.length > 0 && ` ${step.notes.join(" ")}`}
                  </span>
                  {blocked ? (
                    <span className="run halt">
                      <IconAlertTriangle className="ico" aria-hidden />
                      Left alone
                    </span>
                  ) : (
                    <span className="sz">
                      {plan.action === "mkdir" ? "" : sizeText(step.bytes)}
                      {step.kind === "folder" && plan.action !== "mkdir" ? (
                        <span>{count(step.files, "file")}</span>
                      ) : null}
                    </span>
                  )}
                  {!blocked && step.companions && step.companions.length > 0 && (
                    <div className="renames fm-wide">
                      <ul>
                        {step.companions.map((one) => (
                          <li key={one.from}>
                            <span className="old">{one.from}</span>
                            <span className="new">{one.to}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {!blocked && step.stays && step.stays.length > 0 && (
                    <div className="renames fm-wide">
                      <ul>
                        {step.stays.map((one) => (
                          <li key={one.path}>
                            <span className="new">{one.path}</span>
                            <span className="fm-stay">
                              stays: the target has a file with this name
                              {one.same_size ? " and the same size" : ", of a different size"}
                            </span>
                          </li>
                        ))}
                      </ul>
                      {(step.stay_count ?? 0) > step.stays.length && (
                        <p className="fine">
                          and {(step.stay_count ?? 0) - step.stays.length} more that stay.
                        </p>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>

        {notes.length > 0 && (
          <section className="fm-notes" aria-labelledby="fm-notes-head">
            <h3 id="fm-notes-head">
              <IconInfoCircle className="ico" aria-hidden />
              Good to know
            </h3>
            <ul>
              {notes.map((note) => (
                <li key={note.kind}>
                  <b>{note.title}</b>
                  <span>{note.text}</span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>

      <div className="pop-foot">
        {refused && (
          <p className="err" role="alert">
            {refused.text}
          </p>
        )}
        {!can ? (
          <div className="foot-row">
            <p className="fine">Nothing was changed.</p>
            <span className="fm-acts">
              <button
                type="button"
                className="btn quiet"
                onClick={() => review.refetch()}
                disabled={review.isFetching}
              >
                Check again
              </button>
              <button type="button" className="btn" onClick={() => onChange(null)}>
                Close
              </button>
            </span>
          </div>
        ) : plan.confirm.password ? (
          <div className="pw">
            <div>
              <label htmlFor="fm-password">Your password</label>
              <input
                id="fm-password"
                className={cn("field", refused?.password && "bad")}
                type="password"
                autoComplete="current-password"
                placeholder="Enter it again to confirm"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </div>
            <button type="button" className="btn quiet" onClick={() => onChange(null)}>
              Cancel
            </button>
            <button
              type="submit"
              className={cn("btn", forGood ? "danger" : "primary")}
              disabled={!ready}
            >
              {button}
            </button>
          </div>
        ) : (
          <div className="foot-row">
            <p className="fine">
              {review.isFetching ? "Checking again…" : "Nothing is ever written over."}
            </p>
            <span className="fm-acts">
              <button type="button" className="btn quiet" onClick={() => onChange(null)}>
                Cancel
              </button>
              <button type="submit" className="btn primary" disabled={!ready}>
                {button}
              </button>
            </span>
          </div>
        )}
      </div>
    </form>
  );
}

/* --------------------------------------------------------------- the run */

const STATUS: Record<FileJobStep["status"], { text: string; tone: string }> = {
  waiting: { text: "Waiting", tone: "" },
  running: { text: "Working", tone: "" },
  done: { text: "Done", tone: "ok" },
  skipped: { text: "Left alone", tone: "halt" },
  failed: { text: "Failed", tone: "fail" },
};

function RunStep({ jobId, onChange }: { jobId: string; onChange: Props["onChange"] }) {
  const { data: job, isError } = useFilesJob(jobId);
  const stop = useFilesStop();
  const over = Boolean(job && job.status !== "running");
  const headRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    if (over) headRef.current?.focus({ preventScroll: true });
  }, [over]);

  if (!job) {
    return (
      <div className="pop-body">
        <Dialog.Title render={<h2 />}>
          {isError ? "This run could not be read" : "Loading the run…"}
        </Dialog.Title>
      </div>
    );
  }

  const done = job.steps.filter(
    (step) => step.status !== "waiting" && step.status !== "running"
  ).length;
  const copy = job.progress.copy_bytes ?? 0;
  const copied = Math.min(copy, job.progress.copied_bytes ?? 0);
  const share = copy > 0 ? copied / copy : done / Math.max(1, job.steps.length);
  const failed = job.steps.filter((step) => step.status === "failed").length;
  const finished = job.steps.filter((step) => step.status === "done").length;
  const toBackups = job.steps.some((step) => step.mode === "backup");
  const keptSome =
    !job.rehearsal && job.steps.some((step) => step.mode === "backup" && step.status === "done");

  const rows = (
    <ul className="what">
      {job.steps.map((step) => {
        const status = STATUS[step.status];
        const label = job.rehearsal && step.status === "done" ? "Would run" : status.text;
        return (
          <li
            key={step.key}
            className={cn(
              step.status === "skipped" && "halted",
              step.status === "failed" && "failed"
            )}
          >
            <b>{step.label}</b>
            <span className="does">
              {step.message ||
                (step.to ? `${step.from ? "To" : "In"} ${step.to.text}` : (step.from?.text ?? ""))}
            </span>
            <span className={cn("run", status.tone)}>
              {step.status === "running" && <IconRefresh className="ico spin" aria-hidden />}
              {step.status === "done" && <IconCheck className="ico" aria-hidden />}
              {(step.status === "skipped" || step.status === "failed") && (
                <IconAlertTriangle className="ico" aria-hidden />
              )}
              {label}
            </span>
          </li>
        );
      })}
    </ul>
  );

  if (!over) {
    return (
      <>
        <div className="pop-body">
          <div>
            <Dialog.Title render={<h2 />}>
              {job.rehearsal ? "Rehearsing" : toBackups ? "Moving to Backups" : RUNNING[job.action]}
            </Dialog.Title>
            <p className="sub" aria-live="polite">
              {copy > 0
                ? `${sizeText(copied)} of ${sizeText(copy)} copied. `
                : `${done} of ${job.steps.length} done. `}
              You can close this, it carries on in the background.
            </p>
          </div>
          <div className="progress">
            <i style={{ transform: `scaleX(${share})` }} />
          </div>
          {rows}
        </div>
        <div className="pop-foot">
          <div className="foot-row">
            <p className="fine">
              {copy > 0
                ? "Stop leaves the original where it is and clears the half-made copy."
                : "Every run is recorded in Activity."}
            </p>
            <span className="fm-acts">
              {copy > 0 && (
                <button
                  type="button"
                  className="btn quiet"
                  disabled={stop.isPending || stop.isSuccess}
                  onClick={() => stop.mutate(job.job_id)}
                >
                  {stop.isSuccess ? "Stopping…" : "Stop"}
                </button>
              )}
              <button type="button" className="btn" onClick={() => onChange(null)}>
                Close
              </button>
            </span>
          </div>
        </div>
      </>
    );
  }

  let title = "Nothing was changed";
  if (job.status === "interrupted") title = "The run was cut short";
  else if (job.rehearsal) title = "Rehearsal finished";
  else if (finished) title = failed ? "Done, with something left over" : "Done";

  return (
    <>
      <div className="pop-body">
        <div>
          <Dialog.Title render={<h2 ref={headRef} tabIndex={-1} />}>
            {finished > 0 && !failed && job.status !== "interrupted" && (
              <span className="okmark">
                <IconCheck className="ico" aria-hidden />
              </span>
            )}
            {title}
          </Dialog.Title>
          <p className="sub">{job.message}</p>
        </div>
        {rows}
      </div>
      <div className="pop-foot">
        <div className="foot-row">
          <p className="fine">
            {job.rehearsal ? "Nothing on the media server was touched." : "Recorded in Activity."}
          </p>
          <span className="fm-acts">
            {keptSome && (
              <Link to="/backups" className="btn quiet" onClick={() => onChange(null)}>
                Open Backups
              </Link>
            )}
            <button type="button" className="btn primary" onClick={() => onChange(null)}>
              Close
            </button>
          </span>
        </div>
      </div>
    </>
  );
}

/* ------------------------------------------------------------------- shell */

function partOf(pop: FilesPopState | null): string {
  if (!pop) return "";
  if (pop.kind === "job") return `job:${pop.jobId}`;
  if (pop.kind === "review") return `review:${JSON.stringify(pop.request)}`;
  return `name:${pop.action}:${pop.action === "rename" ? pop.entry.path : pop.path}`;
}

export function FilesPop({ pop, onChange, onStarted }: Props) {
  // Kept while the pop-up animates out, so it does not empty before it is gone.
  const [shown, setShown] = useState(pop);
  if (pop && pop !== shown) setShown(pop);
  const closeRef = useRef<HTMLButtonElement>(null);
  const part = partOf(shown);

  return (
    <Dialog.Root
      open={pop !== null}
      onOpenChange={(open) => {
        if (!open) onChange(null);
      }}
    >
      <Dialog.Portal>
        <Dialog.Backdrop className="rs-backdrop" />
        <Dialog.Popup className="rs-pop fm-pop" initialFocus={closeRef}>
          <div className="pop-top">
            <Dialog.Close ref={closeRef} className="btn quiet x" aria-label="Close">
              <IconX className="ico" aria-hidden />
            </Dialog.Close>
          </div>
          {shown?.kind === "name" && <NameStep key={part} pop={shown} onChange={onChange} />}
          {shown?.kind === "review" && (
            <ReviewStep
              key={part}
              request={shown.request}
              onChange={onChange}
              onStarted={onStarted}
            />
          )}
          {shown?.kind === "job" && <RunStep key={part} jobId={shown.jobId} onChange={onChange} />}
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
