import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { Dialog } from "@base-ui/react/dialog";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconArrowRight,
  IconCheck,
  IconChevronRight,
  IconCircleCheck,
  IconCloud,
  IconDatabase,
  IconEye,
  IconFolder,
  IconPlus,
  IconSearch,
  IconServer,
} from "@tabler/icons-react";
import { useFileFix } from "@/hooks/useMediaFiles";
import { errorText } from "@/lib/api-error";
import type { FileIndexStatus, FixOutcome } from "@/lib/media-file-types";
import { episodeOf, libraryLabel, plural, sourceLabel } from "@/lib/media-index-format";
import {
  FINDING_ACTION,
  commonFolder,
  doneWords,
  examplesShown,
  fileNameOf,
  groupMoves,
  isFileTask,
  marked,
  seasonsSentence,
  taskWords,
  type FileTask,
  type IndexTask,
  type Mark,
  type PickTask,
  type SplitTask,
} from "@/lib/media-index-tasks";
import { cn } from "@/lib/utils";
import { TmdbLink, WordsText } from "./bits";
import { useMediaIndex } from "./context";
import { TaskArt } from "./needs-you";
import { taskForLine, useTaskTitle } from "./task-hooks";

/**
 * A task's pop-up: the side-by-side rows (DragonCP's list | what happened |
 * the disks, or the folders | TMDB) and the task's one action in a footer that
 * stays in view. Record asks first, counts up, then the pop-up turns into the
 * result with the next task's button, so the list can be worked down here.
 */

const LIST = "DragonCP's list";
const DISKS = "On the disks";
const FOLDER = "Folder on the media server";

function Cell({
  side,
  label,
  what,
  className,
  style,
  children,
}: {
  side: "l" | "r";
  label: string;
  what?: ReactNode;
  className?: string;
  style?: CSSProperties;
  children?: ReactNode;
}) {
  return (
    <div className={cn("cell", side, className)} style={style}>
      <span className="side-lab">{label}</span>
      {what && <span className="what">{what}</span>}
      {children}
    </div>
  );
}

function EmptyCell({ side, label, text }: { side: "l" | "r"; label: string; text: string }) {
  return (
    <div className={cn("cell", side, "none")}>
      <span className="side-lab">{label}</span>
      <span>{text}</span>
    </div>
  );
}

function Mid({ verb }: { verb: string }) {
  return (
    <div className="mid">
      <span className="verb">{verb}</span>
    </div>
  );
}

function Ledger({
  left,
  leftIcon,
  right,
  rightIcon,
  children,
}: {
  left: string;
  leftIcon: ReactNode;
  right: string;
  rightIcon: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="ledger">
      <div className="lhead" aria-hidden>
        <div>
          {leftIcon}
          {left}
        </div>
        <div />
        <div>
          {rightIcon}
          {right}
        </div>
      </div>
      {children}
    </div>
  );
}

function Marked({ parts }: { parts: Mark[] }) {
  return (
    <span className="path">
      {parts.map((part, index) => (
        <span key={index} className={part.mark}>
          {part.text}
        </span>
      ))}
    </span>
  );
}

function SameLine({ children }: { children: ReactNode }) {
  return (
    <p className="same-line">
      <IconCheck className="ico" aria-hidden />
      {children}
    </p>
  );
}

/* ------------------------------------------------------------------ the rows */

function MoveRows({ task }: { task: FileTask }) {
  const library = libraryLabel(task.library);
  return (
    <>
      {groupMoves(task.check.examples.moved).map((group) => {
        if (group.kind === "folder") {
          const [before, after] = marked(group.from, group.to);
          return (
            <div className="lrow t-warn moved" key={`${group.from}|${group.to}`}>
              <Cell side="l" label={LIST} what={`Folder in ${library}`}>
                <Marked parts={before} />
              </Cell>
              <Mid verb="Moved" />
              <Cell side="r" label={DISKS} what={`Folder in ${library}`}>
                <Marked parts={after} />
              </Cell>
              <div className="lnote">
                <p>
                  {plural(group.items.length, "file")} in {library}, {seasonsSentence(group.items)}.
                  File names did not change.
                </p>
                <details className="filelist">
                  <summary>
                    <IconChevronRight className="ico" aria-hidden />
                    See the {plural(group.items.length, "file")}
                  </summary>
                  <table>
                    <thead>
                      <tr>
                        <th>Episode</th>
                        <th>File name</th>
                      </tr>
                    </thead>
                    <tbody>
                      {group.items.map((item) => (
                        <tr key={item.to}>
                          <td className="ep">{episodeOf(item.to) || "Other"}</td>
                          <td className="fn">{fileNameOf(item.to)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </details>
              </div>
            </div>
          );
        }
        return group.items.map((item) => {
          const [before, after] = marked(fileNameOf(item.from), fileNameOf(item.to));
          return (
            <div className="lrow t-warn renamed" key={item.from}>
              <Cell side="l" label={LIST} what={`File in ${group.from || library}`}>
                <Marked parts={before} />
              </Cell>
              <Mid verb="Renamed" />
              <Cell side="r" label={DISKS} what={`File in ${group.to || library}`}>
                <Marked parts={after} />
              </Cell>
            </div>
          );
        });
      })}
    </>
  );
}

/** The files a new, missing or changed task lists, under the folder they share. */
function Paths({ paths }: { paths: string[] }) {
  const shared = commonFolder(paths);
  return (
    <>
      {paths.map((path) => (
        <span className="path" key={path}>
          {shared ? path.slice(shared.length + 1) : path}
        </span>
      ))}
    </>
  );
}

function FileRows({ task }: { task: FileTask }) {
  const library = libraryLabel(task.library);
  if (task.kind === "moved") return <MoveRows task={task} />;
  const paths = task.check.examples[task.kind];
  const where = `${plural(task.count, "file")} in ${commonFolder(paths) || library}`;
  if (task.kind === "new") {
    return (
      <div className="lrow t-ok new">
        <EmptyCell side="l" label={LIST} text="Not in DragonCP's list" />
        <Mid verb="New" />
        <Cell side="r" label={DISKS} what={where}>
          <Paths paths={paths} />
        </Cell>
      </div>
    );
  }
  if (task.kind === "missing") {
    return (
      <div className="lrow t-bad gone">
        <Cell side="l" label={LIST} what={where}>
          <Paths paths={paths} />
        </Cell>
        <Mid verb="Gone" />
        <EmptyCell side="r" label={DISKS} text="Not on any disk" />
      </div>
    );
  }
  return (
    <div className="lrow t-warn changed">
      <Cell side="l" label={LIST} what={where}>
        <Paths paths={paths} />
      </Cell>
      <Mid verb="Changed" />
      <Cell side="r" label={DISKS} what="Same names">
        <span>A different size or date now</span>
      </Cell>
    </div>
  );
}

function SplitRows({ task }: { task: SplitTask }) {
  return (
    <>
      {task.splits.map((split) => {
        const name = split.tmdb.name ?? "One TMDB title";
        return (
          <div
            className="lrow t-warn split"
            key={`${split.tmdb.kind}-${split.tmdb.id}`}
            style={{ "--rows": split.titles.length } as CSSProperties}
          >
            {split.titles.map((title, index) => (
              <Cell
                key={title.id}
                side="l"
                label={FOLDER}
                style={{ "--row": index + 1 } as CSSProperties}
                what={`${index === 0 ? "Has the TMDB match" : "No match"}, ${
                  title.source === "local"
                    ? "only on the media server"
                    : `known by ${sourceLabel(title.source)}`
                }`}
              >
                <span className="path">{title.folder}</span>
              </Cell>
            ))}
            <Mid verb="Same show" />
            <Cell side="r" label="TMDB" what="One TMDB title">
              <span className="name">
                {name}
                {split.tmdb.year ? ` (${split.tmdb.year})` : ""}
              </span>
              <span className="what">
                TMDB {split.tmdb.id}{" "}
                <TmdbLink kind={split.tmdb.kind} id={split.tmdb.id} name={name}>
                  Open
                </TmdbLink>
              </span>
            </Cell>
          </div>
        );
      })}
      <ol className="steps">
        <li>
          Move the files into one folder on the media server.{" "}
          <b>DragonCP can't move them for you.</b>
        </li>
        <li>
          Press <b>Scan folders</b>. This goes away.
        </li>
      </ol>
    </>
  );
}

function PickRows({ task }: { task: PickTask }) {
  const { pickTitles, openPop, titles } = useMediaIndex();
  return (
    <>
      {pickTitles.map((title) => (
        <div className="lrow t-warn pick" key={title.id}>
          <Cell
            side="l"
            label={FOLDER}
            what={`${plural(title.files.count, "file")} in ${libraryLabel(title.media_type)}`}
          >
            <span className="path">{title.folder}</span>
          </Cell>
          <Mid verb="Pick one" />
          <Cell side="r" label="TMDB" className="unsure">
            <span>More than one match</span>
            {titles?.tmdb_key && (
              <button
                type="button"
                className="btn sm"
                onClick={() =>
                  openPop({ type: "tmdb", title, back: { type: "task", key: task.key } })
                }
              >
                <IconSearch className="ico" aria-hidden />
                Pick on TMDB
              </button>
            )}
          </Cell>
        </div>
      ))}
      {task.count > pickTitles.length && (
        <p className="note">
          Showing {pickTitles.length.toLocaleString()} of {task.count.toLocaleString()}. The rest
          are in the library under Need a pick.
        </p>
      )}
    </>
  );
}

/* ------------------------------------------------------------------ footer */

function Progress({ status }: { status: FileIndexStatus }) {
  const total = status.total ?? 0;
  const done = status.done ?? 0;
  const counting = status.phase === "fixing" && total > 0;
  const label = status.paused
    ? `Waiting: ${status.paused.toLowerCase()}. Carries on by itself.`
    : counting
      ? `Recording ${done.toLocaleString()} of ${total.toLocaleString()}…`
      : status.phase === "fixing"
        ? "Recording…"
        : "Checking the disks first…";
  return (
    <>
      <div
        className={cn("progress", !counting && "wait")}
        role="progressbar"
        aria-label="Recording"
        aria-valuemin={0}
        aria-valuemax={total || undefined}
        aria-valuenow={counting ? done : undefined}
      >
        <i style={counting ? { transform: `scaleX(${done / total})` } : undefined} />
      </div>
      <p className="note" aria-live="polite">
        {label}
      </p>
    </>
  );
}

/** What recording a finding did, when the task is still open after it. */
function FixNotice({ fixed }: { fixed: FixOutcome }) {
  if (fixed.refused) {
    return (
      <p className="refused" role="status">
        <IconAlertTriangle className="ico" aria-hidden />
        {fixed.refused}
      </p>
    );
  }
  const parts = [`${doneWords(fixed).title}.`];
  if (fixed.skipped) {
    parts.push(
      `${plural(fixed.skipped, "file")} skipped: no longer as the check saw ${fixed.skipped === 1 ? "it" : "them"}, so the list below still has ${fixed.skipped === 1 ? "it" : "them"}.`
    );
  }
  if (fixed.done + fixed.skipped < fixed.found) parts.push("Stopped part way.");
  return (
    <p className="okline" role="status">
      <IconCircleCheck className="ico" aria-hidden />
      {parts.join(" ")}
    </p>
  );
}

function FileFooter({
  task,
  status,
  asking,
  setAsking,
  onSent,
}: {
  task: FileTask;
  status: FileIndexStatus | undefined;
  asking: boolean;
  setAsking: (asking: boolean) => void;
  onSent: (startedAt: string | null) => void;
}) {
  const fix = useFileFix();
  const action = FINDING_ACTION[task.kind];
  const askRef = useRef<HTMLButtonElement>(null);
  const yesRef = useRef<HTMLButtonElement>(null);
  const wasAsking = useRef(false);
  const here = Boolean(
    status?.running && status.fix?.library === task.library && status.fix?.finding === task.kind
  );
  const busyElsewhere = Boolean(status?.running && !here);

  useEffect(() => {
    if (asking) yesRef.current?.focus({ preventScroll: true });
    else if (wasAsking.current) askRef.current?.focus({ preventScroll: true });
    wasAsking.current = asking;
  }, [asking]);

  if (here && status) return <Progress status={status} />;

  const send = () =>
    fix.mutate(
      {
        library: task.library,
        finding: task.kind,
        expect: task.count,
        token: task.check.tokens?.[task.kind] ?? "",
      },
      {
        onSuccess: (answer) => {
          setAsking(false);
          if (!answer.started) {
            toast.info("The index is busy. Try again when it finishes.");
            return;
          }
          onSent(answer.index.started_at ?? null);
        },
        onError: (error) => {
          setAsking(false);
          toast.error(errorText(error, "Could not record that."));
        },
      }
    );

  if (asking) {
    return (
      <div className="ask" role="group" aria-label="Confirm">
        <p>{action.ask}</p>
        <div className="actions">
          <button
            ref={yesRef}
            type="button"
            className={cn("btn", task.kind === "missing" ? "danger" : "primary")}
            onClick={() => !fix.isPending && send()}
            aria-busy={fix.isPending || undefined}
          >
            {task.kind !== "missing" && <IconCheck className="ico" aria-hidden />}
            {action.yes(task.count)}
          </button>
          <button type="button" className="btn quiet" onClick={() => setAsking(false)}>
            Cancel
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="actions">
      <button
        ref={askRef}
        type="button"
        className={cn("btn big", task.kind !== "missing" && "primary")}
        onClick={() => setAsking(true)}
        disabled={busyElsewhere}
      >
        {task.kind === "new" ? (
          <IconPlus className="ico" aria-hidden />
        ) : task.kind !== "missing" ? (
          <IconCheck className="ico" aria-hidden />
        ) : null}
        {action.button(task.count)}
      </button>
      <span className="note">
        {busyElsewhere ? "Check files is running. Try again when it finishes." : action.note}
      </span>
    </div>
  );
}

function TitleFooter({ task }: { task: SplitTask | PickTask }) {
  const { showTitles, titles } = useMediaIndex();
  if (task.kind === "split") {
    return (
      <div className="actions">
        <button type="button" className="btn" onClick={() => showTitles("split")}>
          <IconEye className="ico" aria-hidden />
          {task.count === 1 ? "Show both in the library" : "Show them in the library"}
        </button>
        <span className="note">Two different shows? Open the wrong one and change its match.</span>
      </div>
    );
  }
  return (
    <div className="actions">
      <button type="button" className="btn primary big" onClick={() => showTitles("pick")}>
        <IconSearch className="ico" aria-hidden />
        Pick them in the library
      </button>
      <span className="note">
        {titles?.tmdb_key
          ? "Open each one and choose its TMDB match."
          : "No TMDB key is set, so none can be picked until one is added in Integrations."}
      </span>
    </div>
  );
}

/* ------------------------------------------------------------------ the pop-up */

function Head({ task, done, children }: { task: IndexTask; done?: boolean; children: ReactNode }) {
  const { pickTitles } = useMediaIndex();
  const title = useTaskTitle(task);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (done) ref.current?.focus({ preventScroll: true });
  }, [done]);
  return (
    <div className="phead">
      <TaskArt task={task} title={title} pickTitles={pickTitles} />
      <div className={cn("pt", done && "done")} ref={ref} tabIndex={done ? -1 : undefined}>
        <p className="for">{taskForLine(task, title, pickTitles)}</p>
        {children}
      </div>
    </div>
  );
}

export function TaskPop({ taskKey }: { taskKey: string }) {
  const { tasks, files, titles, openPop, closePop, setEscape } = useMediaIndex();
  const live = tasks.find((task) => task.key === taskKey);
  const [kept, setKept] = useState(live);
  // The task leaves the list once recorded; the pop-up keeps it to say so.
  if (live && live !== kept) setKept(live);
  const task = live ?? kept;
  const [asking, setAsking] = useState(false);
  const [sentAt, setSentAt] = useState<string | null | undefined>(undefined);
  const status = files?.index;
  const finished =
    sentAt !== undefined && status && !status.running && status.started_at === sentAt
      ? status
      : null;
  const fixed = finished?.result?.fixed ?? null;

  useEffect(() => {
    const cancelAsk = () => {
      setAsking(false);
      return true;
    };
    setEscape(asking ? cancelAsk : null);
    return () => setEscape(null);
  }, [asking, setEscape]);

  if (!task) return null;
  const words = taskWords(task);

  if (!live) {
    // Recorded (or a newer check no longer lists it): say so, and offer the next one.
    const done = fixed && !fixed.refused ? doneWords(fixed) : null;
    const next = tasks[0];
    return (
      <>
        <div className="pop-body">
          <Head task={task} done>
            <Dialog.Title>
              <span className="okmark">
                <IconCheck className="ico" aria-hidden />
              </span>
              {done?.title ?? "Nothing left here"}
            </Dialog.Title>
            <p className="why">{done?.why ?? "The newest check no longer lists this."}</p>
          </Head>
        </div>
        <div className="pop-foot">
          <div className="actions">
            {next && (
              <button
                type="button"
                className="btn primary big"
                onClick={() => openPop({ type: "task", key: next.key })}
              >
                <IconArrowRight className="ico" aria-hidden />
                Next: {taskWords(next).short.toLowerCase()}
              </button>
            )}
            <button type="button" className={cn("btn", !next && "primary big")} onClick={closePop}>
              {next ? "Close" : "Done"}
            </button>
            {!next && <span className="note">Nothing else needs you.</span>}
          </div>
        </div>
      </>
    );
  }

  const file = isFileTask(task) ? task : null;
  const library = file ? libraryLabel(file.library) : "";
  const libraryFiles = file ? (files?.summary.libraries[file.library]?.files ?? 0) : 0;
  const same = file
    ? Math.max(0, libraryFiles - file.check.moved - file.check.missing - file.check.changed)
    : 0;
  const matched = titles?.summary.tmdb.matched ?? 0;
  const shown = file ? examplesShown(file) : 0;

  return (
    <>
      <div className="pop-body">
        <Head task={task}>
          <Dialog.Title>{words.title}</Dialog.Title>
          <p className="why">
            <WordsText words={words.why} />
          </p>
        </Head>
        {fixed && <FixNotice fixed={fixed} />}
        {finished?.phase === "failed" && (
          <p className="refused" role="status">
            <IconAlertTriangle className="ico" aria-hidden />
            Recording failed: {finished.error}
          </p>
        )}
        {file ? (
          <>
            <Ledger
              left={LIST}
              leftIcon={<IconDatabase className="ico" aria-hidden />}
              right={DISKS}
              rightIcon={<IconServer className="ico" aria-hidden />}
            >
              <FileRows task={file} />
            </Ledger>
            {shown < file.count && (
              <p className="note">
                The list shows {shown.toLocaleString()} of {file.count.toLocaleString()}. The button
                below covers all of them.
              </p>
            )}
            <SameLine>
              {plural(same, `other file in ${library} is`, `other files in ${library} are`)} the
              same on both sides.
            </SameLine>
          </>
        ) : (
          <>
            <Ledger
              left="Folders on the media server"
              leftIcon={<IconFolder className="ico" aria-hidden />}
              right="TMDB"
              rightIcon={<IconCloud className="ico" aria-hidden />}
            >
              {task.kind === "split" ? (
                <SplitRows task={task as SplitTask} />
              ) : (
                <PickRows task={task as PickTask} />
              )}
            </Ledger>
            <SameLine>
              {plural(matched, "other folder matches", "other folders match")} a TMDB title.
            </SameLine>
          </>
        )}
      </div>
      <div className="pop-foot">
        {file ? (
          <FileFooter
            task={file}
            status={status}
            asking={asking}
            setAsking={setAsking}
            onSent={setSentAt}
          />
        ) : (
          <TitleFooter task={task as SplitTask | PickTask} />
        )}
      </div>
    </>
  );
}
