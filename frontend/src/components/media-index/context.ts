import { createContext, useContext } from "react";
import type { FilesOverview } from "@/lib/media-file-types";
import type { IndexTask } from "@/lib/media-index-tasks";
import type {
  MediaTitle,
  TitleListItem,
  TitleState,
  TitlesOverview,
} from "@/lib/media-title-types";

/** What the page's one pop-up shows. Opening another swaps it in place. */
export type Pop =
  | { type: "task"; key: string }
  | { type: "title"; title: TitleListItem }
  | { type: "file"; fileId: number }
  /** The TMDB picker; `back` is where it returns after a pick. */
  | { type: "tmdb"; title: MediaTitle; back: Pop | null };

export interface MediaIndexApi {
  /** `opener` gets the focus back when the pop-up closes. */
  openPop: (pop: Pop, opener?: HTMLElement | null) => void;
  closePop: () => void;
  /** Close the pop-up and show the titles in one state in the library. */
  showTitles: (state: TitleState) => void;
  /** Close the pop-up and show one title's files in the library. */
  openFiles: (titleId: number) => void;
  /** A pop-up part that handles Escape itself (an open question) registers here. */
  setEscape: (handler: (() => boolean) | null) => void;
  tasks: IndexTask[];
  titles: TitlesOverview | undefined;
  files: FilesOverview | undefined;
  /** Titles waiting for a TMDB pick, for the pick task. */
  pickTitles: TitleListItem[];
}

export const MediaIndexContext = createContext<MediaIndexApi | null>(null);

export function useMediaIndex(): MediaIndexApi {
  const api = useContext(MediaIndexContext);
  if (!api) throw new Error("useMediaIndex outside the Media index page");
  return api;
}
