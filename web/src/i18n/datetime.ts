import type { Language } from "./index";

/** Anything the host renders as a date/time. */
export type DateValue = Date | number | string;

export type DateFormatOptions = {
  /** `full` keeps the year; `short` is month/day only. Default `full`. */
  style?: "full" | "short";
  /** Include seconds in a time value. Default `false`. */
  seconds?: boolean;
  /** IANA zone; omit to use the viewer's local time. */
  timeZone?: string;
};

// One locale per language. `en` keeps the compact numeric form the host has
// always rendered; `zhs` uses the Chinese Intl form (2026年12月7日 21:07:56).
const DATE_LOCALES: Record<Language, string> = { en: "en-US", zhs: "zh-CN" };

export function dateLocale(language: Language): string {
  return DATE_LOCALES[language] ?? DATE_LOCALES.en;
}

function toDate(value: DateValue | null | undefined): Date | null {
  if (value == null || value === "") return null;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function dateOptions(language: Language, style: "full" | "short"): Intl.DateTimeFormatOptions {
  if (language === "zhs") {
    return style === "short"
      ? { month: "long", day: "numeric" }
      : { year: "numeric", month: "long", day: "numeric" };
  }
  return style === "short"
    ? { month: "2-digit", day: "2-digit" }
    : { year: "numeric", month: "2-digit", day: "2-digit" };
}

function timeOptions(options: DateFormatOptions): Intl.DateTimeFormatOptions {
  return {
    hour: "2-digit",
    minute: "2-digit",
    ...(options.seconds ? { second: "2-digit" } : {}),
    hour12: false,
    ...(options.timeZone ? { timeZone: options.timeZone } : {}),
  };
}

/** Localized date. `en` renders 12/07/2026, `zhs` renders 2026年12月7日. */
export function formatDate(
  value: DateValue | null | undefined,
  language: Language,
  options: DateFormatOptions = {},
): string {
  const date = toDate(value);
  if (!date) return "";
  const style = options.style ?? "full";
  const resolved: Intl.DateTimeFormatOptions = {
    ...dateOptions(language, style),
    ...(options.timeZone ? { timeZone: options.timeZone } : {}),
  };
  return date.toLocaleDateString(dateLocale(language), resolved);
}

/** Localized clock time; 24-hour in both languages. */
export function formatTime(
  value: DateValue | null | undefined,
  language: Language,
  options: DateFormatOptions = {},
): string {
  const date = toDate(value);
  if (!date) return "";
  return date.toLocaleTimeString(dateLocale(language), timeOptions(options));
}

/** Localized date and time, separated by a space. */
export function formatDateTime(
  value: DateValue | null | undefined,
  language: Language,
  options: DateFormatOptions = {},
): string {
  const date = formatDate(value, language, options);
  if (!date) return "";
  const time = formatTime(value, language, options);
  return time ? `${date} ${time}` : date;
}
