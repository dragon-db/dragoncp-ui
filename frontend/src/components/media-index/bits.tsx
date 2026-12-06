import { useState, type ReactNode } from "react";
import {
  IconDeviceTv,
  IconExternalLink,
  IconFlame,
  IconMovie,
  IconPhoto,
} from "@tabler/icons-react";
import type { FileLibrary } from "@/lib/media-file-types";
import { sizeParts, tmdbPoster, tmdbUrl } from "@/lib/media-index-format";
import type { Words } from "@/lib/media-index-tasks";

/** Small parts the Media index page and its pop-up share. */

const LIBRARY_ICON = { movies: IconMovie, tvshows: IconDeviceTv, anime: IconFlame } as const;

export function LibIcon({ library }: { library: string | null | undefined }) {
  const Icon =
    library && library in LIBRARY_ICON ? LIBRARY_ICON[library as FileLibrary] : IconPhoto;
  return <Icon className="ico" aria-hidden />;
}

/**
 * A TMDB poster over its library's glyph, so a slow or blocked picture is
 * never a blank box. It fades in once loaded.
 */
export function Poster({
  path,
  library,
  width = "w342",
  className = "poster",
  children,
}: {
  path: string | null | undefined;
  library: string | null | undefined;
  width?: "w92" | "w154" | "w342" | "w500";
  className?: string;
  children?: ReactNode;
}) {
  const src = tmdbPoster(path, width);
  const [loaded, setLoaded] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  return (
    <span className={className}>
      <span className="ph" aria-hidden>
        <LibIcon library={library} />
      </span>
      {src && failed !== src && (
        <img
          src={src}
          alt=""
          loading="lazy"
          decoding="async"
          referrerPolicy="no-referrer"
          className={loaded === src ? "ld" : undefined}
          onLoad={() => setLoaded(src)}
          onError={() => setFailed(src)}
        />
      )}
      {children}
    </span>
  );
}

/** "7.19 TB" with the unit a size smaller. */
export function Size({ bytes }: { bytes: number | null | undefined }) {
  const [value, unit] = sizeParts(bytes);
  return (
    <>
      {value}
      <small>{unit}</small>
    </>
  );
}

/** The title's TMDB page, in a new tab. Nothing without an id. */
export function TmdbLink({
  kind,
  id,
  name,
  className = "tmdb",
  children = "TMDB",
}: {
  kind: "movie" | "tv" | null | undefined;
  id: number | null | undefined;
  name: string;
  className?: string;
  children?: ReactNode;
}) {
  const url = tmdbUrl(kind, id);
  if (!url) return null;
  return (
    <a
      className={className}
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={`Open ${name} on TMDB (new tab)`}
      onClick={(event) => event.stopPropagation()}
    >
      {children}
      <IconExternalLink className="ico" aria-hidden />
    </a>
  );
}

export function WordsText({ words }: { words: Words }) {
  return (
    <>
      {words.map((part, index) =>
        typeof part === "string" ? part : <b key={index}>{part.strong}</b>
      )}
    </>
  );
}
