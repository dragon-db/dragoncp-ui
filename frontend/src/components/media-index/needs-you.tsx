import { useLayoutEffect, useRef } from "react";
import { IconArrowRight, IconCheck, IconEye, IconSearch } from "@tabler/icons-react";
import {
  VERB,
  groupMoves,
  leadKey,
  taskWords,
  ticketButton,
  type IndexTask,
} from "@/lib/media-index-tasks";
import type { TitleListItem } from "@/lib/media-title-types";
import { plural } from "@/lib/media-index-format";
import { cn } from "@/lib/utils";
import { Poster, WordsText } from "./bits";
import { useMediaIndex } from "./context";
import { taskForLine, useTaskTitle } from "./task-hooks";

/**
 * Needs you: one ticket per thing to look at. Every ticket has the same three
 * rows (tag and title, detail, button), shared across a row of tickets, so
 * they line up. The button opens the pop-up with the side-by-side rows and
 * the task's one action.
 */

/** The picture for a task: its poster, three for a pick, or the library's glyph. */
export function TaskArt({
  task,
  title,
  pickTitles,
}: {
  task: IndexTask;
  title: TitleListItem | null;
  pickTitles: TitleListItem[];
}) {
  if (task.kind === "pick") {
    const shown = pickTitles.slice(0, 3);
    return (
      <div className="fan" aria-hidden>
        {(shown.length ? shown : [null, null, null]).map((pick, index) => (
          <Poster
            key={pick?.id ?? index}
            path={pick?.tmdb?.poster}
            library={pick?.media_type ?? "tvshows"}
            width="w154"
            className="tp"
          />
        ))}
      </div>
    );
  }
  if (task.kind === "split") {
    const split = task.splits[0];
    return (
      <div aria-hidden>
        <Poster
          path={split?.tmdb.poster}
          library={split?.titles[0]?.media_type}
          width="w154"
          className="tp"
        />
      </div>
    );
  }
  return (
    <div aria-hidden>
      <Poster
        path={title?.tmdb?.poster}
        library={title?.media_type ?? task.library}
        width="w154"
        className="tp"
      />
    </div>
  );
}

/** For moved files the ticket says where they went; the others say why it matters. */
function TicketDetail({ task }: { task: IndexTask }) {
  if (task.kind !== "moved") {
    return (
      <p className="why">
        <WordsText words={taskWords(task).why} />
      </p>
    );
  }
  const groups = groupMoves(task.check.examples.moved);
  const first = groups[0];
  if (!first) return null;
  const [before, after] =
    first.kind === "folder"
      ? [first.from, first.to]
      : [first.items[0].from.split("/").pop(), first.items[0].to.split("/").pop()];
  return (
    <>
      <p className="gist">
        <span className="old">{before}</span>
        <IconArrowRight className="ico" aria-hidden />
        <span className="sr">renamed to</span>
        <span className="new">{after}</span>
      </p>
      {groups.length > 1 && <p className="also">and {plural(groups.length - 1, "more change")}</p>}
    </>
  );
}

function Ticket({ task, lead }: { task: IndexTask; lead: boolean }) {
  const { openPop, pickTitles } = useMediaIndex();
  const title = useTaskTitle(task);
  const verb = VERB[task.kind];
  const id = `mi-tk-${task.key.replace(":", "-")}`;
  return (
    <article className="ticket" aria-labelledby={id}>
      <div className="t-art">
        <TaskArt task={task} title={title} pickTitles={pickTitles} />
      </div>
      <div className="t-head">
        <p className="t-meta">
          <span className={cn("verb", `t-${verb.tone}`)}>{verb.label}</span>
          <span className="t-for">{taskForLine(task, title, pickTitles)}</span>
        </p>
        <h3 id={id}>{taskWords(task).title}</h3>
      </div>
      <div className="t-body">
        <TicketDetail task={task} />
      </div>
      <div className="t-foot">
        <button
          type="button"
          className={cn("btn", lead && "primary")}
          data-task={task.key}
          onClick={(event) => openPop({ type: "task", key: task.key }, event.currentTarget)}
        >
          {task.kind === "pick" ? (
            <IconSearch className="ico" aria-hidden />
          ) : (
            <IconEye className="ico" aria-hidden />
          )}
          {ticketButton(task)}
        </button>
      </div>
    </article>
  );
}

/** As many 21rem tickets as fit, then balanced: five are 3 + 2, never 4 + 1. */
function useBalancedColumns(count: number, ready: boolean) {
  const ref = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const section = ref.current;
    if (!section) return;
    const layout = () => {
      const box = section.querySelector<HTMLElement>(".tickets");
      if (!box) return;
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
      const min = 21 * rem;
      const gap = 0.875 * rem;
      const fit = Math.max(1, Math.floor((section.clientWidth + gap) / (min + gap)));
      const cols = Math.min(fit, Math.ceil(count / Math.ceil(count / fit)));
      box.style.setProperty("--cols", String(cols));
    };
    layout();
    const observer = new ResizeObserver(layout);
    observer.observe(section);
    return () => observer.disconnect();
  }, [count, ready]);
  return ref;
}

export function NeedsYou({ ready, indexed }: { ready: boolean; indexed: boolean }) {
  const { tasks } = useMediaIndex();
  const ref = useBalancedColumns(tasks.length, ready);
  const lead = leadKey(tasks);
  if (!ready) return null;
  if (!tasks.length) {
    // Before the first index there is nothing to say "all recorded" about.
    if (!indexed) return null;
    return (
      <section className="needs" ref={ref} aria-label="Needs you">
        <p className="clear" id="mi-clear" tabIndex={-1}>
          <IconCheck className="ico" aria-hidden />
          <span>
            <b>Nothing needs you.</b> Every folder and file on the media server is recorded.
          </span>
        </p>
      </section>
    );
  }
  return (
    <section className="needs" ref={ref} aria-labelledby="mi-needs-h">
      <h2 className="sec" id="mi-needs-h" tabIndex={-1}>
        {tasks.length === 1 ? "1 thing needs you" : `${tasks.length} things need you`}
      </h2>
      <div className="tickets" data-n={Math.min(tasks.length, 3)}>
        {tasks.map((task) => (
          <Ticket key={task.key} task={task} lead={task.key === lead} />
        ))}
      </div>
    </section>
  );
}
