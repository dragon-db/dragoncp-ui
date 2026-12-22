import { useEffect, useMemo, useRef, useState, type DragEvent, type FormEvent } from "react";
import { Dialog } from "@base-ui/react/dialog";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import {
  IconAlertTriangle,
  IconArrowRight,
  IconBadgeCc,
  IconChevronDown,
  IconFile,
  IconFileInfo,
  IconFolder,
  IconLink,
  IconMovie,
  IconPhoto,
  IconPlus,
  IconVolume,
  IconCheck,
  IconFlask,
  IconRefresh,
  IconUpload,
  IconX,
} from "@tabler/icons-react";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { reviewUpload, sendUpload, useUploadTypes, type UploadChoice } from "@/hooks/useLocalFiles";
import { errorText } from "@/lib/api-error";
import type { FileLibrary, UploadKind, UploadVerdict } from "@/lib/local-files-types";
import {
  companionName,
  goesWith,
  langProblem,
  languageName,
  matchVideo,
  readTags,
  splitEnding,
  type NameTags,
} from "@/lib/upload-names";
import { cn } from "@/lib/utils";
import { sizeText } from "./vocab";

/**
 * The pop-up that sends files from this device into the folder open in
 * Explore's Local view. A bottom sheet on a phone.
 *
 * Choose, read the server's word on each file, then send. The server sees
 * only names, sizes and the first bytes until the button is pressed, and it
 * checks each file again from what really arrives. Nothing is written over.
 *
 * A subtitle or audio file can be named after a video in the folder here,
 * because Jellyfin attaches it only when the names match.
 */

export interface UploadTarget {
  library: FileLibrary;
  /** The folder the files go into, inside the library. */
  path: string;
  /** "TV Shows / Example Show / Season 01". */
  where: string;
  /** The names of the video files in that folder. */
  videos: string[];
  /** Opened from one video: what is chosen is named after it. */
  beside?: string;
  /** Files dropped on the page, already chosen. */
  files?: File[];
}

interface Row {
  key: string;
  file: File;
  /** The file's first bytes, base64. null when the device would not read it. */
  head: string | null;
  /** The video this file is named after. '' keeps the name it has. */
  video: string;
  tags: NameTags;
  /** A name typed by hand. null while the name follows the choices above. */
  typed: string | null;
}

interface Sent {
  status: "waiting" | "sending" | "done" | "refused" | "stopped" | "left";
  message: string;
  bytes: number;
}

const COMPANIONS: ReadonlySet<UploadKind> = new Set<UploadKind>(["subtitle", "audio"]);

const KIND_ICONS = {
  subtitle: IconBadgeCc,
  audio: IconVolume,
  video: IconMovie,
  image: IconPhoto,
  info: IconFileInfo,
  stream: IconLink,
};

function FileIcon({ kind }: { kind: UploadKind | null }) {
  const Icon = kind ? KIND_ICONS[kind] : IconFile;
  return <Icon className="up-icon" data-kind={kind} aria-hidden />;
}

let serial = 0;

function count(number: number, word: string) {
  return `${number} ${word}${number === 1 ? "" : "s"}`;
}

async function headOf(file: File, bytes: number): Promise<string | null> {
  try {
    const start = new Uint8Array(await file.slice(0, bytes).arrayBuffer());
    let text = "";
    for (let at = 0; at < start.length; at += 4096) {
      text += String.fromCharCode(...start.subarray(at, at + 4096));
    }
    return btoa(text);
  } catch {
    // A folder dropped as if it were a file, or a file the device took away.
    return null;
  }
}

function nameOf(row: Row, companion: boolean): string {
  const name =
    row.typed ??
    (companion && row.video ? companionName(row.video, row.file.name, row.tags) : row.file.name);
  // One spelling for accented letters, the one the server keeps. A file from a
  // Mac or an iPhone often arrives in the other.
  return name.normalize("NFC");
}

function Body({
  target,
  onClose,
  sending,
}: {
  target: UploadTarget;
  onClose: () => void;
  /** Set while a file is on its way, so the pop-up is not closed under it. */
  sending: { current: boolean };
}) {
  const { library, path, where, videos, beside } = target;
  const queryClient = useQueryClient();
  const types = useUploadTypes();
  const [rows, setRows] = useState<Row[]>([]);
  const [dragging, setDragging] = useState(false);
  const [reading, setReading] = useState(false);
  const [dropped, setDropped] = useState(0);
  const [phase, setPhase] = useState<"choose" | "sending" | "done">("choose");
  const [sent, setSent] = useState<Record<string, Sent>>({});
  // What Jellyfin was told about the files of this upload: the last word wins.
  const [jellyfin, setJellyfin] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);
  const headRef = useRef<HTMLHeadingElement>(null);
  const stopRef = useRef<AbortController | null>(null);
  const startedWith = useRef(false);

  const kinds = useMemo(() => {
    const map = new Map<string, UploadKind>();
    for (const kind of types.data?.kinds ?? []) {
      for (const ending of kind.endings) map.set(ending, kind.id);
    }
    return map;
  }, [types.data]);
  const kindOf = (name: string) => kinds.get(splitEnding(name)[1].toLowerCase()) ?? null;
  const isCompanion = (row: Row) => {
    const kind = kindOf(row.file.name);
    return kind !== null && COMPANIONS.has(kind);
  };

  const headBytes = types.data?.head_bytes;
  const most = types.data?.max_files ?? 100;

  const add = async (files: File[]) => {
    if (!files.length || !headBytes) return;
    setReading(true);
    const fresh: Row[] = [];
    for (const file of files) {
      const kind = kindOf(file.name);
      const companion = kind !== null && COMPANIONS.has(kind);
      // A file already named after a video here keeps its name.
      const named = companion && goesWith(file.name, beside ? [beside] : videos);
      fresh.push({
        key: `f${(serial += 1)}`,
        file,
        head: await headOf(file, headBytes),
        video: companion && !named ? (beside ?? matchVideo(file.name, videos) ?? "") : "",
        tags: readTags(file.name),
        typed: null,
      });
    }
    setRows((now) => {
      const all = [...now, ...fresh];
      setDropped(Math.max(0, all.length - most));
      return all.slice(0, most);
    });
    setReading(false);
  };

  // Files dropped on the page arrive with the pop-up, once the list of kinds is known.
  useEffect(() => {
    if (startedWith.current || !headBytes || !target.files?.length) return;
    startedWith.current = true;
    void add(target.files);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [headBytes, target.files]);

  // Leaving the page while a file is on its way would cut it off.
  useEffect(() => {
    if (phase !== "sending") return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [phase]);
  useEffect(
    () => () => {
      stopRef.current?.abort();
      sending.current = false;
    },
    [sending]
  );
  useEffect(() => {
    if (phase !== "choose") headRef.current?.focus({ preventScroll: true });
  }, [phase]);

  /* ---- the server's word on each file ---- */

  const choices: UploadChoice[] = useMemo(
    () =>
      rows.map((row) => {
        const kind = kinds.get(splitEnding(row.file.name)[1].toLowerCase());
        const companion = kind !== undefined && COMPANIONS.has(kind);
        return {
          key: row.key,
          name: nameOf(row, companion),
          size: row.file.size,
          head: row.head,
        };
      }),
    [rows, kinds]
  );
  const asked = useDebouncedValue(choices, 250);
  const review = useQuery({
    queryKey: ["local-files-upload-review", library, path, asked.map((one) => [one.key, one.name])],
    queryFn: ({ signal }) => reviewUpload(library, path, asked, signal),
    enabled: asked.length > 0 && phase === "choose",
    placeholderData: keepPreviousData,
    gcTime: 0,
    staleTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const settled = !reading && asked === choices && !review.isFetching;
  const verdicts = new Map<string, UploadVerdict>();
  for (const verdict of review.data?.files ?? []) verdicts.set(verdict.key, verdict);
  const verdictOf = (choice: UploadChoice) => {
    const verdict = verdicts.get(choice.key);
    return verdict && verdict.name === choice.name ? verdict : null;
  };
  const stopped = rows.length > 0 ? (review.data?.stop ?? "") : "";
  const ready =
    stopped || review.isError
      ? []
      : choices.filter((choice) => verdictOf(choice)?.state === "ready");
  const rehearsal = Boolean(review.data?.rehearsal ?? types.data?.rehearsal);
  const failed = review.isError
    ? errorText(review.error, "The server did not answer. Nothing was sent.")
    : "";

  const change = (key: string, patch: Partial<Row>) =>
    setRows((now) => now.map((row) => (row.key === key ? { ...row, ...patch } : row)));
  const retag = (key: string, patch: Partial<NameTags>) =>
    setRows((now) =>
      now.map((row) =>
        row.key === key ? { ...row, tags: { ...row.tags, ...patch }, typed: null } : row
      )
    );

  /* ---- sending ---- */

  const begin = async (event: FormEvent) => {
    event.preventDefault();
    if (sending.current || !settled || !ready.length) return;
    const queue = ready.map((choice) => ({
      choice,
      file: rows.find((row) => row.key === choice.key)!.file,
    }));
    const going = new Set(queue.map((one) => one.choice.key));
    const state: Record<string, Sent> = {};
    for (const choice of choices) {
      state[choice.key] = going.has(choice.key)
        ? { status: "waiting", message: "", bytes: 0 }
        : {
            status: "left",
            message: verdictOf(choice)?.why || "Left out.",
            bytes: 0,
          };
    }
    const mark = (key: string, patch: Partial<Sent>) => {
      state[key] = { ...state[key], ...patch };
      setSent({ ...state });
    };
    const controller = new AbortController();
    stopRef.current = controller;
    sending.current = true;
    setSent({ ...state });
    setJellyfin("");
    setPhase("sending");

    for (const { choice, file } of queue) {
      if (controller.signal.aborted) {
        mark(choice.key, { status: "stopped", message: "Stopped before this was sent." });
        continue;
      }
      mark(choice.key, { status: "sending" });
      try {
        const saved = await sendUpload(
          library,
          path,
          choice.name,
          file,
          (bytes) => mark(choice.key, { bytes: Math.min(bytes, file.size) }),
          controller.signal
        );
        mark(choice.key, { status: "done", message: saved.message, bytes: file.size });
        if (saved.jellyfin) setJellyfin(saved.jellyfin);
      } catch (error) {
        if (axios.isCancel(error)) {
          mark(choice.key, { status: "stopped", message: "Stopped. None of this file was kept." });
        } else {
          mark(choice.key, {
            status: "refused",
            message: errorText(
              error,
              "The connection dropped before the whole file arrived. Nothing was kept."
            ),
          });
        }
      }
    }
    stopRef.current = null;
    sending.current = false;
    setPhase("done");
    queryClient.invalidateQueries({ queryKey: ["local-files"] });
  };

  const drop = (event: DragEvent) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    // The page behind takes dropped files too: this drop is the pop-up's.
    event.stopPropagation();
    setDragging(event.type === "dragover");
    if (event.type === "drop" && !reading) void add(Array.from(event.dataTransfer.files));
  };

  const heading = beside ? "Add subtitles or audio" : "Upload files";

  /* ---- sending and after ---- */

  if (phase !== "choose") {
    const order = choices.filter((choice) => sent[choice.key]);
    const sending = order.filter((choice) => sent[choice.key].status !== "left");
    const total = sending.reduce((sum, choice) => sum + choice.size, 0);
    const gone = sending.reduce((sum, choice) => sum + sent[choice.key].bytes, 0);
    const done = sending.filter((choice) => sent[choice.key].status === "done").length;
    const over = phase === "done";
    const percent = Math.floor((gone / Math.max(total, 1)) * 100);
    const interrupted = sending.some((choice) => sent[choice.key].status === "stopped");
    const title = !over
      ? rehearsal
        ? "Rehearsing"
        : "Uploading"
      : interrupted
        ? rehearsal
          ? "Rehearsal stopped"
          : "Upload stopped"
        : !done
          ? rehearsal
            ? "No files passed"
            : "Nothing uploaded"
          : rehearsal
            ? "Rehearsal finished"
            : done === sending.length
              ? "Upload complete"
              : "Upload finished";
    return (
      <>
        <div className="up-head" data-sending={!over}>
          <Dialog.Title render={<h2 ref={headRef} tabIndex={-1} />}>
            {!over ? (
              <IconRefresh className="ico spin" aria-hidden />
            ) : done === order.length ? (
              <IconCheck className="ico text-emerald-300" aria-hidden />
            ) : (
              <IconAlertTriangle className="ico text-amber-300" aria-hidden />
            )}
            {title}
          </Dialog.Title>
          {over ? (
            <p className="sub" role="status">
              {count(done, "file")} {rehearsal ? "checked" : "uploaded"}
              {order.length > done && ` · ${order.length - done} left out`}.{" "}
              {rehearsal
                ? `Test mode. Nothing was saved.${done && jellyfin ? ` ${jellyfin}` : ""}`
                : done
                  ? `Saved in ${where}. ${jellyfin || "Jellyfin shows new files after its next library scan."}`
                  : "Nothing on the media server changed."}
            </p>
          ) : (
            <>
              <div className="up-line">
                <span>
                  {done} of {sending.length} complete · {sizeText(gone)} of {sizeText(total)}
                </span>
                <span>{percent}%</span>
              </div>
              <div
                className="progress"
                role="progressbar"
                aria-label="Bytes sent"
                aria-valuenow={percent}
              >
                <i style={{ transform: `scaleX(${gone / Math.max(1, total)})` }} />
              </div>
            </>
          )}
        </div>
        <div className="pop-body">
          <ul className="up-list">
            {order.map((choice) => {
              const state = sent[choice.key];
              const status = state.status;
              const word =
                status === "done"
                  ? rehearsal
                    ? "Checked"
                    : "Uploaded"
                  : status === "sending"
                    ? state.bytes === choice.size
                      ? "Checking…"
                      : `${Math.floor((100 * state.bytes) / Math.max(choice.size, 1))}%`
                    : status === "refused"
                      ? "Not taken"
                      : status === "stopped"
                        ? "Stopped"
                        : status === "left"
                          ? "Left out"
                          : "Waiting";
              return (
                <li key={choice.key} className="up-result">
                  <FileIcon kind={kindOf(choice.name)} />
                  <div>
                    {choice.name}
                    <div className="up-meta">
                      {status === "done" || status === "waiting"
                        ? sizeText(choice.size)
                        : status === "sending"
                          ? `${sizeText(state.bytes)} of ${sizeText(choice.size)} sent`
                          : state.message}
                    </div>
                  </div>
                  <span className="up-status" data-status={status}>
                    {status === "done" && <IconCheck aria-hidden />}
                    {word}
                  </span>
                </li>
              );
            })}
          </ul>
        </div>
        <div className="pop-foot">
          {over ? (
            <div className="up-line">
              <button
                type="button"
                className="btn quiet"
                onClick={() => {
                  setRows([]);
                  setSent({});
                  setJellyfin("");
                  setDropped(0);
                  setPhase("choose");
                }}
              >
                Upload more
              </button>
              <button type="button" className="btn primary" onClick={onClose}>
                Close
              </button>
            </div>
          ) : (
            <div className="up-line">
              <span className="fine">
                Keep this open.{" "}
                {rehearsal ? "Nothing will be saved." : "Stopping keeps only completed files."}
              </span>
              <button type="button" className="btn" onClick={() => stopRef.current?.abort()}>
                Stop
              </button>
            </div>
          )}
        </div>
      </>
    );
  }

  /* ---- choosing ---- */

  const companions = rows.filter(isCompanion);
  const total = ready.reduce((sum, choice) => sum + choice.size, 0);
  const pick = () => inputRef.current?.click();
  return (
    <form
      className="fm-form"
      data-dragging={dragging}
      onSubmit={begin}
      onDragOver={drop}
      onDrop={drop}
      onDragLeave={(event) => {
        if (!(
          event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget)
        ))
          setDragging(false);
      }}
    >
      <div className="up-head">
        <Dialog.Title render={<h2 />}>{heading}</Dialog.Title>
        {rehearsal && (
          <p className="up-test">
            <IconFlask aria-hidden /> Test mode · Files are checked. Nothing is saved.
          </p>
        )}
        <p className="up-destination">
          <IconFolder aria-hidden />
          {where}
        </p>
        {beside && !rows.length && (
          <p className="up-destination">
            <FileIcon kind="video" />
            {beside}
          </p>
        )}
      </div>
      <div className="pop-body">
        <input
          ref={inputRef}
          type="file"
          multiple
          hidden
          aria-hidden
          tabIndex={-1}
          onChange={(event) => {
            void add(Array.from(event.target.files ?? []));
            event.target.value = "";
          }}
        />

        {types.isError ? (
          <p className="err" role="alert">
            {errorText(types.error, "The server did not answer.")}
          </p>
        ) : rows.length === 0 ? (
          <>
            <button
              type="button"
              className="up-empty"
              disabled={!headBytes || reading}
              onClick={pick}
            >
              <IconUpload aria-hidden />
              <span>{reading ? "Reading…" : "Choose files"}</span>
              <span className="up-meta">
                <span className="up-drop">Or drop files here · </span>Up to {most} files at a time
              </span>
            </button>
            {beside && (
              <p className="up-meta">
                Subtitles and audio take the video’s name so Jellyfin can attach them.
              </p>
            )}
            <details className="up-types">
              <summary>
                Supported file types <IconChevronDown aria-hidden />
              </summary>
              <ul>
                {types.data?.kinds.map((kind) => (
                  <li key={kind.id}>
                    <FileIcon kind={kind.id} />
                    <span>{kind.label}</span>
                    <span className="up-meta">{kind.endings.join(" ")}</span>
                  </li>
                ))}
              </ul>
            </details>
            <div className="up-kinds">
              {types.data?.kinds.map((kind) => (
                <span key={kind.id}>
                  <FileIcon kind={kind.id} />
                  {kind.label}
                </span>
              ))}
            </div>
          </>
        ) : (
          <>
            <div className="up-line">
              <span>{count(rows.length, "file")} chosen</span>
              <button
                type="button"
                className="btn quiet"
                onClick={pick}
                disabled={reading || rows.length >= most}
              >
                <IconPlus className="ico" aria-hidden />
                {reading ? "Reading…" : "Add more"}
              </button>
            </div>
            {dropped > 0 && (
              <p className="err" role="alert">
                One upload takes {most} files. {count(dropped, "file")} more were left off the list:
                send them afterwards.
              </p>
            )}
            {stopped && (
              <p className="err" role="alert">
                {stopped}
              </p>
            )}
            {failed && (
              <p className="err" role="alert">
                {failed}
              </p>
            )}
            <ul className="up-list">
              {rows.map((row, index) => {
                const choice = choices[index];
                const verdict = verdictOf(choice);
                const blocked = verdict?.state === "blocked";
                const companion = isCompanion(row);
                const badLang = companion && row.video ? langProblem(row.tags.lang) : "";
                const spoken = companion && row.video ? languageName(row.tags.lang) : "";
                const id = `up-${row.key}`;
                return (
                  <li key={row.key} className="up-item">
                    <details open={rows.length === 1 && companion}>
                      <summary>
                        <span className="sr-only">Edit file </span>
                        <FileIcon kind={kindOf(row.file.name)} />
                        <span className="up-file">
                          <span className="up-filename">{row.file.name}</span>
                          <span className="up-meta">
                            {sizeText(row.file.size)}
                            {verdict?.kind_label && ` · ${verdict.kind_label}`}
                          </span>
                        </span>
                        <span
                          className="up-status"
                          data-status={blocked ? "left" : verdict && !stopped ? "done" : undefined}
                        >
                          {blocked ? (
                            <>
                              <IconAlertTriangle aria-hidden />
                              Left out
                            </>
                          ) : !verdict ? (
                            failed ? (
                              "Not checked"
                            ) : (
                              "Checking…"
                            )
                          ) : stopped ? (
                            "On hold"
                          ) : (
                            <>
                              <IconCheck aria-hidden />
                              Ready
                            </>
                          )}
                        </span>
                        <IconChevronDown aria-hidden className="up-chevron" />
                        {choice.name !== row.file.name && (
                          <span className="up-preview">
                            <IconArrowRight aria-hidden />
                            <span>
                              <span className="sr-only">Saved as </span>
                              {choice.name}
                            </span>
                          </span>
                        )}
                        {blocked && <span className="up-warning">{verdict.why}</span>}
                        {verdict?.notes.map((note) => (
                          <span key={note} className="up-warning">
                            {note}
                          </span>
                        ))}
                        {badLang && (
                          <span className="up-warning">
                            {badLang} The code is left out of the suggested name.
                          </span>
                        )}
                      </summary>
                      <div className="up-edit">
                        {companion && videos.length > 0 && (
                          <div className="up-pair">
                            <label htmlFor={`${id}-video`}>Goes with</label>
                            <div className="up-video">
                              <span aria-hidden>{row.video || "Keep the name it has"}</span>
                              <IconChevronDown aria-hidden />
                              <select
                                id={`${id}-video`}
                                value={row.video}
                                onChange={(event) =>
                                  change(row.key, { video: event.target.value, typed: null })
                                }
                              >
                                <option value="">Keep the name it has</option>
                                {videos.map((video) => (
                                  <option key={video} value={video}>
                                    {video}
                                  </option>
                                ))}
                              </select>
                            </div>
                          </div>
                        )}
                        {companion && row.video && (
                          <div className="up-tags">
                            <div className="up-lang">
                              <label htmlFor={`${id}-lang`}>Language</label>
                              <input
                                id={`${id}-lang`}
                                className={cn("field", badLang && "bad")}
                                placeholder="en"
                                autoComplete="off"
                                autoCapitalize="none"
                                spellCheck={false}
                                value={row.tags.lang}
                                onChange={(event) => retag(row.key, { lang: event.target.value })}
                                onKeyDown={(event) => {
                                  if (event.key === "Enter") event.preventDefault();
                                }}
                              />
                              {spoken && !badLang && <span className="up-meta">{spoken}</span>}
                            </div>
                            <label className="up-tick">
                              <input
                                type="checkbox"
                                checked={row.tags.forced}
                                onChange={(event) =>
                                  retag(row.key, { forced: event.target.checked })
                                }
                              />
                              Forced
                            </label>
                            <label className="up-tick">
                              <input
                                type="checkbox"
                                checked={row.tags.sdh}
                                onChange={(event) => retag(row.key, { sdh: event.target.checked })}
                              />
                              Hard of hearing
                            </label>
                            {companions.length > 1 && row.tags.lang.trim() && !badLang && (
                              <button
                                type="button"
                                className="btn quiet"
                                onClick={() =>
                                  setRows((now) =>
                                    now.map((other) =>
                                      isCompanion(other) && other.video
                                        ? {
                                            ...other,
                                            tags: { ...other.tags, lang: row.tags.lang },
                                            typed: null,
                                          }
                                        : other
                                    )
                                  )
                                }
                              >
                                Use language for all
                              </button>
                            )}
                          </div>
                        )}
                        <div className="up-name">
                          <label htmlFor={`${id}-name`}>Saved as</label>
                          <textarea
                            id={`${id}-name`}
                            rows={2}
                            className={cn("field", blocked && "bad")}
                            autoComplete="off"
                            autoCapitalize="none"
                            spellCheck={false}
                            value={choice.name}
                            onChange={(event) =>
                              change(row.key, { typed: event.target.value.replace(/[\r\n]/g, "") })
                            }
                          />
                        </div>
                      </div>
                    </details>
                    <button
                      type="button"
                      className="btn quiet up-remove"
                      aria-label={`Take ${row.file.name} off the list`}
                      onClick={() => setRows((now) => now.filter((one) => one.key !== row.key))}
                    >
                      <IconX className="ico" aria-hidden />
                    </button>
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </div>

      <div className="pop-foot">
        <div className="up-line">
          <div className="up-meta" role="status">
            {!rows.length ? (
              "Review names before uploading. Existing files stay untouched."
            ) : !settled ? (
              "Checking…"
            ) : failed || stopped ? (
              "Upload unavailable"
            ) : (
              <>
                {ready.length} ready{ready.length > 0 && ` · ${sizeText(total)}`}
                {rows.length > ready.length && (
                  <span className="up-warning"> · {rows.length - ready.length} left out</span>
                )}
              </>
            )}
          </div>
          <div className="fm-acts">
            <button type="button" className="btn quiet" onClick={onClose}>
              Cancel
            </button>
            {rows.length > 0 &&
              (failed ? (
                <button
                  type="button"
                  className="btn"
                  onClick={() => void review.refetch()}
                  disabled={!settled}
                >
                  Retry
                </button>
              ) : (
                <button type="submit" className="btn primary" disabled={!settled || !ready.length}>
                  {rehearsal ? "Rehearse" : "Upload"}
                  {ready.length > 0 && ` ${ready.length}`}
                </button>
              ))}
          </div>
        </div>
      </div>
    </form>
  );
}

export function UploadPop({
  target,
  onClose,
}: {
  target: UploadTarget | null;
  onClose: () => void;
}) {
  // Kept while the pop-up animates out, so it does not empty before it is gone.
  const [shown, setShown] = useState(target);
  const [turn, setTurn] = useState(0);
  if (target && target !== shown) {
    setShown(target);
    setTurn((now) => now + 1);
  }
  const closeRef = useRef<HTMLButtonElement>(null);
  // A file on its way is not dropped by a stray tap outside: Stop is the way out.
  const sendingRef = useRef(false);

  return (
    <Dialog.Root
      open={target !== null}
      onOpenChange={(open) => {
        if (!open && !sendingRef.current) onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Backdrop className="rs-backdrop" />
        <Dialog.Popup className="rs-pop fm-pop up-pop" initialFocus={closeRef}>
          <div className="pop-top">
            <Dialog.Close ref={closeRef} className="btn quiet x" aria-label="Close">
              <IconX className="ico" aria-hidden />
            </Dialog.Close>
          </div>
          {shown && <Body key={turn} target={shown} onClose={onClose} sending={sendingRef} />}
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
