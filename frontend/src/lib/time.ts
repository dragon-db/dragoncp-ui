/**
 * The one place the interface reads a time or puts one into words.
 *
 * Every time a person sees is in the display zone and format the backend
 * declares (`timeutil.DISPLAY_RULE`: IST, 12-hour). The rule is not written
 * here. The served page carries it inline; a page served by something else
 * (the Vite dev server, the Docker image) asks `/api/time-rule` before its
 * first render. See `ensureTimeRule`.
 *
 * Nothing outside this file may build a `Date`, call `Date.parse`, or format
 * one (`toLocaleTimeString`, `toLocaleDateString`, `Intl.DateTimeFormat`).
 * The lint rule in `eslint.config.js` enforces that. `Date.now()` is fine
 * anywhere: it is a plain number with no zone in it.
 *
 * This file imports nothing, so `npm test` can run it under Node directly.
 */

export interface TimeRule {
  /** IANA zone every time is shown in, e.g. "Asia/Kolkata". */
  zone: string;
  zone_label: string;
  /** Patterns built from the tokens YYYY MMM DD D HH H hh h mm ss A. */
  patterns: {
    clock: string;
    clock_seconds: string;
    day: string;
    day_short: string;
    date_time: string;
    date_time_short: string;
  };
  months: string[];
  /** The server's own offset from UTC, for a time that arrives with no zone. */
  server_offset_minutes: number;
}

/** Anything the API hands over as a time, or a number this page made itself. */
export type TimeInput = string | number | Date | null | undefined;

const CONFIG_ELEMENT_ID = "dragoncp-config";
const TOKEN = /YYYY|MMM|DD|D|HH|H|hh|h|mm|ss|A/g;
const ZONELESS = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?$/;
const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;
const NUMERIC = /^-?\d+(?:\.\d+)?$/;
/** Epoch values above this are milliseconds, the same line the backend draws. */
const MILLISECONDS_FROM = 1e11;

let rule: TimeRule | null = readInlineRule();
let partsFormat: Intl.DateTimeFormat | null = null;

// ---------------------------------------------------------------------------
// The rule
// ---------------------------------------------------------------------------

function isRule(value: unknown): value is TimeRule {
  const candidate = value as TimeRule | null;
  return Boolean(
    candidate &&
    typeof candidate.zone === "string" &&
    candidate.patterns &&
    typeof candidate.patterns.clock === "string" &&
    Array.isArray(candidate.months) &&
    candidate.months.length === 12
  );
}

function readInlineRule(): TimeRule | null {
  if (typeof document === "undefined") return null;
  try {
    const text = document.getElementById(CONFIG_ELEMENT_ID)?.textContent;
    const found = text ? (JSON.parse(text) as { time_rule?: unknown }).time_rule : null;
    return isRule(found) ? found : null;
  } catch {
    return null;
  }
}

/** Sets the rule. Used by `ensureTimeRule` and by the tests. */
export function setTimeRule(next: TimeRule | null): void {
  rule = next;
  partsFormat = null;
}

export function hasTimeRule(): boolean {
  return rule !== null;
}

/** "IST": the short name of the zone every time is shown in. */
export function zoneLabel(): string {
  return rule?.zone_label ?? "";
}

async function fetchRule(): Promise<boolean> {
  try {
    const base = import.meta.env?.VITE_API_URL || "/api";
    const response = await fetch(`${base}/time-rule`, { cache: "no-store" });
    if (!response.ok) return false;
    const body = (await response.json()) as { time_rule?: unknown };
    if (!isRule(body.time_rule)) return false;
    setTimeRule(body.time_rule);
    return true;
  } catch {
    return false;
  }
}

/**
 * Resolves once the display rule is known, or after `giveUpAfterMs`.
 *
 * Immediate when the page was served by DragonCP, which is every production
 * load. Otherwise it asks the backend, a few times. If the backend cannot be
 * reached it resolves anyway so the sign-in screen can say so, and keeps
 * asking in the background; until an answer comes, times fall back to the
 * device's own format, and with no backend there are none to show.
 */
export async function ensureTimeRule(giveUpAfterMs = 4000): Promise<void> {
  if (rule) return;
  const startedAt = Date.now();
  while (Date.now() - startedAt < giveUpAfterMs) {
    if (await fetchRule()) return;
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
  const retry = setInterval(async () => {
    if (rule || (await fetchRule())) clearInterval(retry);
  }, 5000);
}

// ---------------------------------------------------------------------------
// Reading
// ---------------------------------------------------------------------------

/**
 * Any time the API sends, as epoch milliseconds. Null for nothing, or for
 * text that is not a time.
 *
 * The API sends UTC with the zone marked. The rest is tolerance, and follows
 * the backend reader exactly: a zone-less value with a space is UTC (SQLite
 * wrote it), one with a `T` is the server's local time, a number is epoch
 * seconds, or milliseconds when it is large enough to be.
 */
export function toMs(value: TimeInput): number | null {
  if (value == null) return null;
  if (value instanceof Date) return finite(value.getTime());
  if (typeof value === "number") return fromEpoch(value);

  const text = value.trim();
  if (!text) return null;
  if (NUMERIC.test(text)) return fromEpoch(Number(text));

  const zoneless = ZONELESS.exec(text);
  if (zoneless) {
    const [, y, mo, d, h, mi, s, fraction] = zoneless;
    const ms = fraction ? Math.round(Number(`0.${fraction}`) * 1000) : 0;
    const asUtc = Date.UTC(+y, +mo - 1, +d, +h, +mi, s ? +s : 0, ms);
    if (text.includes(" ")) return asUtc;
    return asUtc - (rule?.server_offset_minutes ?? 0) * 60_000;
  }

  const dateOnly = DATE_ONLY.exec(text);
  if (dateOnly) {
    // A calendar date has no moment. Noon UTC keeps it on the same day in
    // every zone the display rule could name.
    return Date.UTC(+dateOnly[1], +dateOnly[2] - 1, +dateOnly[3], 12);
  }

  return finite(Date.parse(text));
}

/** The same reading as a `Date`, for the rare caller that needs one. */
export function parseApiTime(value: TimeInput): Date | null {
  const ms = toMs(value);
  return ms == null ? null : new Date(ms);
}

/** The current moment as the API writes one: `2026-12-06T07:29:00.000Z`. */
export function nowIso(): string {
  return new Date().toISOString();
}

function finite(ms: number): number | null {
  return Number.isFinite(ms) ? ms : null;
}

function fromEpoch(value: number): number | null {
  if (!Number.isFinite(value)) return null;
  return Math.abs(value) >= MILLISECONDS_FROM ? value : value * 1000;
}

// ---------------------------------------------------------------------------
// Wall-clock parts in the display zone
// ---------------------------------------------------------------------------

interface Parts {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
}

function partsOf(ms: number): Parts {
  if (!partsFormat) {
    partsFormat = new Intl.DateTimeFormat("en-US", {
      // No rule means no backend answered; the device's own zone is all there is.
      timeZone: rule?.zone,
      hourCycle: "h23",
      year: "numeric",
      month: "numeric",
      day: "numeric",
      hour: "numeric",
      minute: "numeric",
      second: "numeric",
    });
  }
  const found: Record<string, number> = {};
  for (const part of partsFormat.formatToParts(new Date(ms))) {
    if (part.type !== "literal") found[part.type] = Number(part.value);
  }
  return {
    year: found.year,
    month: found.month,
    day: found.day,
    hour: found.hour % 24,
    minute: found.minute,
    second: found.second,
  };
}

const pad = (n: number) => String(n).padStart(2, "0");

function render(parts: Parts, pattern: string, months: string[]): string {
  const hour12 = parts.hour % 12 || 12;
  const words: Record<string, string> = {
    YYYY: String(parts.year).padStart(4, "0"),
    MMM: months[parts.month - 1],
    DD: pad(parts.day),
    D: String(parts.day),
    HH: pad(parts.hour),
    H: String(parts.hour),
    hh: pad(hour12),
    h: String(hour12),
    mm: pad(parts.minute),
    ss: pad(parts.second),
    A: parts.hour < 12 ? "AM" : "PM",
  };
  return pattern.replace(TOKEN, (token) => words[token]);
}

function format(value: TimeInput, pattern: keyof TimeRule["patterns"]): string {
  const ms = toMs(value);
  if (ms == null) return "";
  // Reached only when the backend never answered at start; see ensureTimeRule.
  if (!rule) return new Date(ms).toLocaleString();
  return render(partsOf(ms), rule.patterns[pattern], rule.months);
}

/** "2026-12-06": the calendar day a moment falls on, in the display zone. */
export function dayKey(value: TimeInput): string {
  const ms = toMs(value);
  if (ms == null) return "";
  const parts = partsOf(ms);
  return `${String(parts.year).padStart(4, "0")}-${pad(parts.month)}-${pad(parts.day)}`;
}

// ---------------------------------------------------------------------------
// Words a person reads
// ---------------------------------------------------------------------------

/** `12:59 PM`, or `12:59:07 PM` with seconds. */
export function clock(value: TimeInput, options: { seconds?: boolean } = {}): string {
  return format(value, options.seconds ? "clock_seconds" : "clock");
}

/**
 * `6 Dec 2026`. A bare `2026-12-06` (an air date) is printed as that calendar
 * day with no zone applied. `year: "auto"` drops the year when it is this one.
 */
export function day(value: TimeInput, options: { year?: boolean | "auto" } = {}): string {
  const withYear = wantsYear(value, options.year);
  if (typeof value === "string" && rule) {
    const dateOnly = DATE_ONLY.exec(value.trim());
    if (dateOnly) {
      const parts = {
        year: +dateOnly[1],
        month: +dateOnly[2],
        day: +dateOnly[3],
        hour: 0,
        minute: 0,
        second: 0,
      };
      return render(parts, rule.patterns[withYear ? "day" : "day_short"], rule.months);
    }
  }
  return format(value, withYear ? "day" : "day_short");
}

/** `6 Dec 2026, 12:59 PM`. `year: "auto"` drops the year when it is this one. */
export function dateTime(value: TimeInput, options: { year?: boolean | "auto" } = {}): string {
  return format(value, wantsYear(value, options.year) ? "date_time" : "date_time_short");
}

/**
 * The shortest stamp that is still unambiguous: `12:59 PM` for today,
 * otherwise `6 Dec, 12:59 PM` (with the year when it is not this one).
 */
export function stamp(value: TimeInput, options: { seconds?: boolean; now?: number } = {}): string {
  const ms = toMs(value);
  if (ms == null) return "";
  if (dayKey(ms) === dayKey(options.now ?? Date.now())) {
    return clock(ms, { seconds: options.seconds });
  }
  return dateTime(ms, { year: "auto" });
}

function wantsYear(value: TimeInput, year: boolean | "auto" | undefined): boolean {
  if (year !== "auto") return year ?? true;
  const key = typeof value === "string" && DATE_ONLY.test(value.trim()) ? value : dayKey(value);
  return key.slice(0, 4) !== dayKey(Date.now()).slice(0, 4);
}

/**
 * How long ago: `just now`, `5 min ago`, `3 h ago`, `2 days ago`.
 *
 * `short` gives `5m ago`, `3h ago`, `2d ago` for a tight row. `dateAfterDays`
 * switches to the date once the moment is that many days old.
 */
export function ago(
  value: TimeInput,
  options: { now?: number; short?: boolean; dateAfterDays?: number } = {}
): string {
  const ms = toMs(value);
  if (ms == null) return "";
  const seconds = ((options.now ?? Date.now()) - ms) / 1000;
  if (options.dateAfterDays != null && seconds >= options.dateAfterDays * 86400) {
    return day(ms, { year: "auto" });
  }
  if (seconds < 45) return "just now";
  if (options.short) {
    if (seconds < 3600) return `${Math.max(1, Math.floor(seconds / 60))}m ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
    return `${Math.floor(seconds / 86400)}d ago`;
  }
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`;
  const days = Math.round(seconds / 86400);
  return `${days} day${days === 1 ? "" : "s"} ago`;
}

/** Whether a moment falls on today's date in the display zone. */
export function isToday(value: TimeInput, now: number = Date.now()): boolean {
  const key = dayKey(value);
  return key !== "" && key === dayKey(now);
}

/**
 * Whether a calendar date (`2026-12-06`) is still to come, judged by today's
 * date in the display zone rather than the device's.
 */
export function isFutureDay(date: string | null | undefined, now: number = Date.now()): boolean {
  if (!date) return false;
  const key = DATE_ONLY.test(date.trim()) ? date.trim() : dayKey(date);
  return key !== "" && key > dayKey(now);
}
