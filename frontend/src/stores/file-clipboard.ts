import { create } from "zustand";
import type { FileEntry, FileLibrary } from "@/lib/local-files-types";

/**
 * What was cut or copied in Explore's Local view, waiting to be pasted.
 *
 * Kept outside the page so it survives opening another folder, another
 * library, or the Remote view and back. It is only a note of what was picked:
 * nothing on the media server changes until a paste is reviewed and run.
 */
export interface ClipItem {
  path: string;
  name: string;
  kind: FileEntry["kind"];
}

export interface Clip {
  mode: "cut" | "copy";
  library: FileLibrary;
  items: ClipItem[];
}

interface ClipboardState {
  clip: Clip | null;
  hold: (mode: Clip["mode"], library: FileLibrary, entries: FileEntry[]) => void;
  clear: () => void;
}

export const useFileClipboard = create<ClipboardState>((set) => ({
  clip: null,
  hold: (mode, library, entries) =>
    set({
      clip: entries.length
        ? {
            mode,
            library,
            items: entries.map(({ path, name, kind }) => ({ path, name, kind })),
          }
        : null,
    }),
  clear: () => set({ clip: null }),
}));
