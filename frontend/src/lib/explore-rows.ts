/** The title's folder on the media server. `name` is the remote server's, which can differ. */
export function folderHere(entry: { name: string; local_name?: string | null }): string {
  return entry.local_name || entry.name;
}

/**
 * What "Dry run" rehearses for the files picked: the first button that would do
 * something. Download brings only what is missing, so with nothing missing it
 * is Replace.
 */
export function rehearsedOperation(files: Array<{ label: string }>): "download" | "replace" {
  return files.some((file) => file.label === "MISSING") ? "download" : "replace";
}
