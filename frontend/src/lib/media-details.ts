/**
 * What a file holds, said the way a person reads it, and how two copies differ.
 *
 * The readers answer in codes (`jpn`, 6 channels, 3840×2160, transfer 16);
 * the file details window shows "Japanese", "5.1", "4K", "HDR10". The
 * comparison is always from one direction — what you would get by taking the
 * remote server's copy — because that is the decision Explore exists for.
 */
import type { MediaInfo, MediaTrack } from "./media-tools-types";

// ------------------------------------------------------------------ languages

/**
 * ISO 639-2 codes (both the bibliographic `ger` and terminology `deu` forms)
 * to the two-letter code `Intl.DisplayNames` names reliably. MediaInfo already
 * answers in two letters; mkvmerge and ffprobe in three.
 */
const TWO_LETTER: Record<string, string> = {
  eng: "en",
  jpn: "ja",
  ger: "de",
  deu: "de",
  fre: "fr",
  fra: "fr",
  spa: "es",
  ita: "it",
  por: "pt",
  rus: "ru",
  chi: "zh",
  zho: "zh",
  kor: "ko",
  dut: "nl",
  nld: "nl",
  swe: "sv",
  nor: "no",
  nob: "nb",
  nno: "nn",
  dan: "da",
  fin: "fi",
  pol: "pl",
  cze: "cs",
  ces: "cs",
  hun: "hu",
  gre: "el",
  ell: "el",
  tur: "tr",
  ara: "ar",
  heb: "he",
  hin: "hi",
  tha: "th",
  vie: "vi",
  ind: "id",
  may: "ms",
  msa: "ms",
  ukr: "uk",
  rum: "ro",
  ron: "ro",
  bul: "bg",
  hrv: "hr",
  srp: "sr",
  slo: "sk",
  slk: "sk",
  slv: "sl",
  est: "et",
  lav: "lv",
  lit: "lt",
  ice: "is",
  isl: "is",
  per: "fa",
  fas: "fa",
  tam: "ta",
  tel: "te",
  kan: "kn",
  mal: "ml",
  ben: "bn",
  mar: "mr",
  tgl: "tl",
  fil: "fil",
  cat: "ca",
  baq: "eu",
  eus: "eu",
  glg: "gl",
  wel: "cy",
  cym: "cy",
  urd: "ur",
  pan: "pa",
  guj: "gu",
  ori: "or",
  sin: "si",
  nep: "ne",
  khm: "km",
  lao: "lo",
  bur: "my",
  mya: "my",
  mon: "mn",
  geo: "ka",
  kat: "ka",
  arm: "hy",
  hye: "hy",
  alb: "sq",
  sqi: "sq",
  mac: "mk",
  mkd: "mk",
  bos: "bs",
  gle: "ga",
  afr: "af",
  swa: "sw",
  zul: "zu",
  amh: "am",
  yid: "yi",
  lat: "la",
  epo: "eo",
  kaz: "kk",
  uzb: "uz",
  aze: "az",
  tat: "tt",
  bel: "be",
  ltz: "lb",
  fao: "fo",
  glv: "gv",
  mlt: "mt",
  haw: "haw",
  yue: "yue",
  cmn: "zh",
};

/** Codes that say "no particular language" rather than naming one. */
const NO_LANGUAGE = new Set(["und", "zxx", "mis", "mul", "qaa", ""]);

/** The variants worth naming: same language, a different audience. */
const VARIANTS: Record<string, Record<string, string>> = {
  es: {
    "419": "Latin America",
    la: "Latin America",
    mx: "Latin America",
    ar: "Latin America",
    co: "Latin America",
    us: "Latin America",
    es: "Spain",
  },
  pt: { br: "Brazil", pt: "Portugal" },
  fr: { ca: "Canada", fr: "France" },
  zh: {
    hant: "Traditional",
    tw: "Traditional",
    hk: "Traditional",
    mo: "Traditional",
    hans: "Simplified",
    cn: "Simplified",
    sg: "Simplified",
  },
};

let displayNames: Intl.DisplayNames | null | undefined;
function intlName(code: string): string | null {
  if (displayNames === undefined) {
    try {
      displayNames = new Intl.DisplayNames(["en"], { type: "language" });
    } catch {
      displayNames = null;
    }
  }
  try {
    const name = displayNames?.of(code);
    return name && name.toLowerCase() !== code.toLowerCase() ? name : null;
  } catch {
    return null;
  }
}

/** `eng`, `en` and `en-US` are all `en`; null when the track names no language. */
export function baseLanguage(track: Pick<MediaTrack, "language" | "language_ietf">): string | null {
  const raw = (track.language_ietf || track.language || "").toLowerCase().trim();
  const first = raw.split(/[-_]/)[0] ?? "";
  if (NO_LANGUAGE.has(first)) return null;
  return TWO_LETTER[first] ?? first;
}

/** "Japanese", "Spanish (Latin America)", or "Unknown language". */
export function languageLabel(track: Pick<MediaTrack, "language" | "language_ietf">): string {
  const base = baseLanguage(track);
  if (!base) return "Unknown language";
  const name = intlName(base) ?? base.toUpperCase();
  const parts = (track.language_ietf || "").toLowerCase().split(/[-_]/).slice(1);
  const variant = parts.map((part) => VARIANTS[base]?.[part]).find(Boolean);
  return variant ? `${name} (${variant})` : name;
}

/** The same, for a language key from `baseLanguage`. */
function nameOf(base: string | null): string {
  return base ? (intlName(base) ?? base.toUpperCase()) : "untagged";
}

// ------------------------------------------------------------------ picture

const RESOLUTION_RANK: Record<string, number> = {
  SD: 1,
  "720p": 2,
  "1080p": 3,
  "1440p": 4,
  "4K": 5,
};

/**
 * The resolution class a person calls it by. Width counts as much as height:
 * a 1920×800 film is 1080p, cropped to its picture's shape.
 */
export function resolutionLabel(width: number | null, height: number | null): string | null {
  const w = width ?? 0;
  const h = height ?? 0;
  if (!w && !h) return null;
  if (w >= 3200 || h >= 2000) return "4K";
  if (w >= 2400 || h >= 1400) return "1440p";
  if (w >= 1800 || h >= 1000) return "1080p";
  if (w >= 1200 || h >= 700) return "720p";
  return "SD";
}

/** The main picture: the default video track, else the first. */
export function mainVideo(info: MediaInfo): MediaTrack | null {
  const videos = info.tracks.filter((track) => track.type === "video");
  return videos.find((track) => track.default) ?? videos[0] ?? null;
}

// ------------------------------------------------------------------ sound

export function channelsLabel(channels: number | null): string | null {
  if (!channels) return null;
  return (
    { 1: "Mono", 2: "Stereo", 3: "2.1", 6: "5.1", 7: "6.1", 8: "7.1" }[channels] ??
    `${channels} channels`
  );
}

// ------------------------------------------------------------------ numbers

export function formatDuration(seconds: number | null): string | null {
  if (seconds === null || !Number.isFinite(seconds)) return null;
  const whole = Math.round(seconds);
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = whole % 60;
  const mm = String(m).padStart(h ? 2 : 1, "0");
  return h ? `${h}:${mm}:${String(s).padStart(2, "0")}` : `${mm}:${String(s).padStart(2, "0")}`;
}

export function formatBitrate(bitsPerSecond: number | null): string | null {
  if (!bitsPerSecond || bitsPerSecond <= 0) return null;
  if (bitsPerSecond >= 1_000_000) return `${(bitsPerSecond / 1_000_000).toFixed(1)} Mb/s`;
  return `${Math.round(bitsPerSecond / 1000)} kb/s`;
}

/** The whole file's average: its size spread over its length. */
export function overallBitrate(size: number | null, seconds: number | null): number | null {
  if (!size || !seconds) return null;
  return (size * 8) / seconds;
}

// ------------------------------------------------------------------ bitrate

/**
 * How a file's data splits between picture and sound, in bits per second.
 *
 * The total is the file's size over its length, so it is always known when
 * both are. Video and audio come from the file's own statistics (mkvmerge
 * writes them when it builds a file); a file built by another tool may not
 * carry them. When only the picture's figure is missing and every audio
 * track's is known, the picture gets what is left of the total, marked as
 * worked out rather than read.
 */
export interface BitrateSplit {
  total: number | null;
  video: number | null;
  videoEstimated: boolean;
  /** Every audio track together. */
  audio: number | null;
  audioTracks: number;
  /** How many of those tracks state their bitrate. */
  audioKnown: number;
}

export function bitrateSplit(info: MediaInfo, size: number | null): BitrateSplit {
  const total = overallBitrate(size, info.duration_seconds);
  const picture = mainVideo(info);
  const audios = info.tracks.filter((track) => track.type === "audio");
  const known = audios.filter((track) => track.bitrate);
  const audio = known.length ? known.reduce((sum, track) => sum + (track.bitrate ?? 0), 0) : null;

  let video = picture?.bitrate ?? null;
  let videoEstimated = false;
  if (!video && picture && total && known.length === audios.length) {
    const subtitles = info.tracks
      .filter((track) => track.type === "subtitles")
      .reduce((sum, track) => sum + (track.bitrate ?? 0), 0);
    const rest = total - (audio ?? 0) - subtitles;
    // Less than a fifth of the file for the picture means a figure is off.
    if (rest > total * 0.2) {
      video = rest;
      videoEstimated = true;
    }
  }
  return {
    total,
    video,
    videoEstimated,
    audio,
    audioTracks: audios.length,
    audioKnown: known.length,
  };
}

/**
 * The remote copy's bitrate against yours: the picture's when both copies
 * state it, otherwise the whole file's.
 *
 * More data for the same picture is a better copy, so the change only counts
 * as better or worse when like is compared with like: the same resolution
 * and video format (a 4 Mb/s HEVC picture can match an 8 Mb/s H.264 one), and
 * for whole files, the same number of audio tracks.
 */
export interface BitrateChange {
  measure: "video" | "total";
  local: number;
  remote: number;
  /** remote ÷ local − 1: −0.36 is 36 % lower. */
  change: number;
  estimated: boolean;
  /** Why the two figures are not like for like, or null when they are. */
  unlike: "resolution" | "format" | "tracks" | null;
}

export function bitrateChange(
  local: MediaInfo,
  localSplit: BitrateSplit,
  remote: MediaInfo,
  remoteSplit: BitrateSplit
): BitrateChange | null {
  const lv = mainVideo(local);
  const rv = mainVideo(remote);
  const video = Boolean(localSplit.video && remoteSplit.video);
  const l = video ? localSplit.video : localSplit.total;
  const r = video ? remoteSplit.video : remoteSplit.total;
  if (!l || !r) return null;

  let unlike: BitrateChange["unlike"] = null;
  if (
    resolutionLabel(lv?.width ?? null, lv?.height ?? null) !==
    resolutionLabel(rv?.width ?? null, rv?.height ?? null)
  )
    unlike = "resolution";
  else if ((lv?.format ?? null) !== (rv?.format ?? null)) unlike = "format";
  else if (!video && localSplit.audioTracks !== remoteSplit.audioTracks) unlike = "tracks";

  return {
    measure: video ? "video" : "total",
    local: l,
    remote: r,
    change: r / l - 1,
    estimated: video && (localSplit.videoEstimated || remoteSplit.videoEstimated),
    unlike,
  };
}

/** Changes smaller than this are ordinary encoder variation, not a different copy. */
export const BITRATE_STEP = 0.2;

/** The tone a bitrate change carries: better, worse, or not a fair comparison. */
export function bitrateTone(change: BitrateChange): DiffTone {
  if (change.unlike || Math.abs(change.change) < BITRATE_STEP) return "neutral";
  return change.change > 0 ? "better" : "worse";
}

/** "36% lower", "53% higher". */
export function percentChange(change: number): string {
  const whole = Math.round(Math.abs(change) * 100);
  return `${whole}% ${change < 0 ? "lower" : "higher"}`;
}

export interface CompareLabels {
  /** Possessive/noun for the baseline file (e.g. "yours" or "the library copy"). */
  base: string;
  /** Noun for the candidate file, mid-sentence (e.g. "the remote copy" or "the kept version"). */
  other: string;
  /** Capitalised noun for the candidate file, sentence start. */
  otherCap: string;
}

const DEFAULT_LABELS: CompareLabels = {
  base: "yours",
  other: "the remote copy",
  otherCap: "The remote copy",
};

function bitrateSentence(
  change: BitrateChange,
  local: MediaInfo,
  remote: MediaInfo,
  labels: CompareLabels = DEFAULT_LABELS
): Difference | null {
  if (Math.abs(change.change) < BITRATE_STEP) return null;
  const about = change.estimated ? "about " : "";
  const r = `${about}${formatBitrate(change.remote)}`;
  const l = `${about}${formatBitrate(change.local)}`;
  const pct = percentChange(change.change);
  const tone = bitrateTone(change);
  const lower = change.change < 0;

  if (change.measure === "video") {
    if (tone !== "neutral")
      return {
        tone,
        text: `${lower ? "Less" : "More"} picture data: ${labels.other}'s video is ${r}, ${labels.base} is ${l} (${pct}).`,
      };
    if (change.unlike === "resolution") {
      const rr = resolutionLabel(
        mainVideo(remote)?.width ?? null,
        mainVideo(remote)?.height ?? null
      );
      const lr = resolutionLabel(mainVideo(local)?.width ?? null, mainVideo(local)?.height ?? null);
      return {
        tone,
        text: `Video bitrate: ${labels.other} is ${r} at ${rr ?? "its size"}, ${labels.base} is ${l} at ${lr ?? "its size"}.`,
      };
    }
    return {
      tone,
      text: `Video bitrate: ${labels.other} is ${r}, ${labels.base} is ${l} (${pct}). Different video formats, so not like for like.`,
    };
  }

  if (tone !== "neutral")
    return {
      tone,
      text: `${lower ? "Less" : "More"} data overall: ${labels.other} averages ${r}, ${labels.base} ${l} (${pct}).`,
    };
  const why =
    change.unlike === "tracks"
      ? "They carry a different number of audio tracks"
      : change.unlike === "resolution"
        ? "Different resolutions"
        : "Different video formats";
  return {
    tone,
    text: `Overall bitrate: ${labels.other} averages ${r}, ${labels.base} ${l} (${pct}). ${why}, so not like for like.`,
  };
}

/** Per language, the track a person would listen to: most channels, then most data. */
function bestAudio(info: MediaInfo): Map<string | null, MediaTrack> {
  const best = new Map<string | null, MediaTrack>();
  for (const track of info.tracks) {
    if (track.type !== "audio") continue;
    const key = baseLanguage(track);
    const held = best.get(key);
    const rank = (t: MediaTrack) => [t.channels ?? 0, t.bitrate ?? 0];
    const [c, b] = rank(track);
    const [hc, hb] = held ? rank(held) : [-1, -1];
    if (c > hc || (c === hc && b > hb)) best.set(key, track);
  }
  return best;
}

/** Sound with a quarter less data, same language and channels, is a thinner encode. */
const AUDIO_STEP = 0.25;

function audioBitrateSentences(
  local: MediaInfo,
  remote: MediaInfo,
  labels: CompareLabels = DEFAULT_LABELS
): Difference[] {
  const out: Difference[] = [];
  const theirs = bestAudio(remote);
  for (const [key, mine] of bestAudio(local)) {
    const other = theirs.get(key);
    if (!other || !mine.bitrate || !other.bitrate) continue;
    // A change of channels is already its own line.
    if ((mine.channels ?? 0) !== (other.channels ?? 0)) continue;
    const change = other.bitrate / mine.bitrate - 1;
    if (change > -AUDIO_STEP && change < AUDIO_STEP / (1 - AUDIO_STEP)) continue;
    const named = (track: MediaTrack, rate: string) =>
      mine.format !== other.format && track.format ? `${track.format} ${rate}` : rate;
    const r = named(other, formatBitrate(other.bitrate)!);
    const l = named(mine, formatBitrate(mine.bitrate)!);
    out.push({
      tone: change < 0 ? "worse" : "better",
      text: `${nameOf(key)} audio has ${change < 0 ? "less" : "more"} data: ${labels.other} is ${r}, ${labels.base} is ${l}.`,
    });
  }
  return out;
}

// ------------------------------------------------------------------ comparing

export type DiffTone = "better" | "worse" | "neutral";

export interface Difference {
  tone: DiffTone;
  text: string;
}

export type Verdict = "same" | "better" | "worse" | "mixed" | "minor";

/** "Japanese", "Japanese and English", "Japanese, English and 3 more". */
function listNames(names: string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  if (names.length <= 3) return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return `${names.slice(0, 2).join(", ")} and ${names.length - 2} more`;
}

/** Languages a track type carries, each with its best channel count (audio). */
function languages(info: MediaInfo, type: "audio" | "subtitles"): Map<string | null, number> {
  const found = new Map<string | null, number>();
  for (const track of info.tracks) {
    if (track.type !== type) continue;
    const key = baseLanguage(track);
    found.set(key, Math.max(found.get(key) ?? 0, track.channels ?? 0));
  }
  return found;
}

/** The language keys one side has and the other does not: for "only here". */
export function onlyOnOneSide(info: MediaInfo, other: MediaInfo | null | undefined): Set<string> {
  const unique = new Set<string>();
  if (!other) return unique;
  for (const type of ["audio", "subtitles"] as const) {
    const theirs = languages(other, type);
    for (const key of languages(info, type).keys()) {
      if (!theirs.has(key)) unique.add(`${type}:${key}`);
    }
  }
  return unique;
}

export function trackKey(track: MediaTrack): string {
  return `${track.type}:${baseLanguage(track)}`;
}

/**
 * What changes if the remote copy replaces yours, one sentence each.
 *
 * Better, worse or neither is about what a person watches: a higher
 * resolution or HDR is better, losing a language or surround sound is worse,
 * a different video format is neither. A fifth more or less picture data at
 * the same resolution and format is better or worse; across formats or
 * resolutions it is said, not judged. Small length differences (under a
 * minute, or 3 %) are the same film or episode with different padding and
 * are not mentioned.
 */
export function compareCopies(
  local: MediaInfo,
  remote: MediaInfo,
  localSize: number | null = null,
  remoteSize: number | null = null,
  labels: CompareLabels = DEFAULT_LABELS
): Difference[] {
  const out: Difference[] = [];

  // Picture.
  const lv = mainVideo(local);
  const rv = mainVideo(remote);
  if (lv && rv) {
    const lr = resolutionLabel(lv.width, lv.height);
    const rr = resolutionLabel(rv.width, rv.height);
    const delta = (RESOLUTION_RANK[rr ?? ""] ?? 0) - (RESOLUTION_RANK[lr ?? ""] ?? 0);
    if (lr && rr && delta > 0)
      out.push({
        tone: "better",
        text: `Sharper picture: ${labels.other} is ${rr}, ${labels.base} is ${lr}.`,
      });
    if (lr && rr && delta < 0)
      out.push({
        tone: "worse",
        text: `Lower resolution: ${labels.other} is ${rr}, ${labels.base} is ${lr}.`,
      });
    if (rv.hdr && !lv.hdr)
      out.push({
        tone: "better",
        text: `${labels.otherCap} is ${rv.hdr}; ${labels.base} is not HDR.`,
      });
    else if (lv.hdr && !rv.hdr)
      out.push({
        tone: "worse",
        text: `${labels.otherCap} is not HDR; ${labels.base} is ${lv.hdr}.`,
      });
    else if (lv.hdr && rv.hdr && lv.hdr !== rv.hdr)
      out.push({
        tone: "neutral",
        text: `HDR differs: ${labels.other} is ${rv.hdr}, ${labels.base} is ${lv.hdr}.`,
      });
    if (lv.format && rv.format && lv.format !== rv.format)
      out.push({
        tone: "neutral",
        text: `Different video format: ${labels.other} is ${rv.format}, ${labels.base} is ${lv.format}.`,
      });
  } else if (lv && !rv) {
    out.push({ tone: "worse", text: `${labels.otherCap} has no picture track.` });
  }

  // How much data the picture (or the whole file) gets.
  const rate = bitrateChange(
    local,
    bitrateSplit(local, localSize),
    remote,
    bitrateSplit(remote, remoteSize)
  );
  const rateLine = rate && bitrateSentence(rate, local, remote, labels);
  if (rateLine) out.push(rateLine);

  // Length.
  const ld = local.duration_seconds;
  const rd = remote.duration_seconds;
  if (ld && rd) {
    const gap = Math.abs(ld - rd);
    if (gap >= 60 && gap / Math.max(ld, rd) >= 0.03) {
      out.push({
        tone: "worse",
        text: `Lengths differ by ${formatDuration(gap)}: ${labels.other} runs ${formatDuration(rd)}, ${labels.base} ${formatDuration(ld)}.`,
      });
    }
  }

  // Audio and subtitles, by language.
  for (const type of ["audio", "subtitles"] as const) {
    const noun = type === "audio" ? "audio" : "subtitles";
    const mine = languages(local, type);
    const theirs = languages(remote, type);
    const lost = [...mine.keys()].filter((key) => !theirs.has(key));
    const gained = [...theirs.keys()].filter((key) => !mine.has(key));
    if (lost.length)
      out.push({
        tone: "worse",
        text: `${labels.otherCap} has no ${listNames(lost.map(nameOf))} ${noun}.`,
      });
    if (gained.length)
      out.push({
        tone: "better",
        text: `${labels.otherCap} adds ${listNames(gained.map(nameOf))} ${noun}.`,
      });
    if (type === "audio") {
      for (const [key, channels] of mine) {
        const other = theirs.get(key);
        if (other === undefined || !channels || !other || other === channels) continue;
        const from = channelsLabel(channels);
        const to = channelsLabel(other);
        out.push(
          other < channels
            ? { tone: "worse", text: `${nameOf(key)} audio drops from ${from} to ${to}.` }
            : { tone: "better", text: `${nameOf(key)} audio goes from ${from} to ${to}.` }
        );
      }
      out.push(...audioBitrateSentences(local, remote, labels));
    }
  }

  // What styled subtitles are drawn with.
  if ((local.fonts ?? 0) > 0 && remote.fonts === 0)
    out.push({
      tone: "worse",
      text: `${labels.otherCap} carries no fonts, so styled subtitles may look plain.`,
    });

  if ((local.chapters ?? 0) > 0 && remote.chapters === 0)
    out.push({ tone: "neutral", text: `${labels.otherCap} has no chapters.` });
  else if (local.chapters === 0 && (remote.chapters ?? 0) > 0)
    out.push({ tone: "neutral", text: `${labels.otherCap} adds chapters.` });

  return out;
}

export function verdictOf(differences: Difference[]): Verdict {
  const better = differences.some((d) => d.tone === "better");
  const worse = differences.some((d) => d.tone === "worse");
  if (better && worse) return "mixed";
  if (worse) return "worse";
  if (better) return "better";
  return differences.length ? "minor" : "same";
}
