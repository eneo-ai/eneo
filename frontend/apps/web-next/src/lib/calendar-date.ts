import type { DateRange } from "@astryxdesign/core/DateRangeInput";

/** A local calendar date as YYYY-MM-DD (Astryx's ISODateString). */
export type IsoDate = DateRange["start"];

/** The local calendar date of `date` (the viewer's day), as YYYY-MM-DD. */
export function isoDate(date: Date): IsoDate {
  const year = String(date.getFullYear()).padStart(4, "0");
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}` as IsoDate;
}

/** The calendar date after `date`. */
export function nextDay(date: IsoDate): IsoDate {
  const day = new Date(`${date}T00:00:00`);
  day.setDate(day.getDate() + 1);
  return isoDate(day);
}

/** The instant a calendar date starts where the viewer is. */
export function dayStart(date: IsoDate): string {
  return new Date(`${date}T00:00:00`).toISOString();
}

/**
 * The last instant of a calendar date where the viewer is, for a server that
 * includes the end of a period: one microsecond before the next day, the
 * precision its times have.
 */
export function dayEnd(date: IsoDate): string {
  const next = new Date(`${date}T00:00:00`);
  next.setDate(next.getDate() + 1);
  // Its own start: where the clocks change at midnight, `date` begins at one.
  next.setHours(0, 0, 0, 0);
  return new Date(next.getTime() - 1).toISOString().replace(".999Z", ".999999Z");
}

/** Validate a date-input/URL calendar date without normalizing impossible dates. */
export function calendarDate(value: string | null | undefined): IsoDate | undefined {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return undefined;
  const instant = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(instant.getTime()) && instant.toISOString().slice(0, 10) === value
    ? (value as IsoDate)
    : undefined;
}

/** One formatter per locale and options: a chart formats hundreds of dates. */
const formatters = new Map<string, Intl.DateTimeFormat>();

/**
 * A calendar date (YYYY-MM-DD) in words, the same day in every time zone: it
 * is formatted as the UTC midnight it names, in UTC. Instants go through
 * ClientTime instead. An invalid date is returned as it is.
 */
export function formatCalendarDate(
  value: string,
  locale: string,
  options: Intl.DateTimeFormatOptions
): string {
  const date = calendarDate(value);
  if (!date) return value;
  // Bounded: callers pass fixed options, in one of the app's locales.
  const key = `${locale}|${JSON.stringify(options)}`;
  let formatter = formatters.get(key);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat(locale, { ...options, timeZone: "UTC" });
    formatters.set(key, formatter);
  }
  return formatter.format(new Date(`${date}T00:00:00Z`));
}

/** The last `days` calendar dates where the viewer is, today included. */
export function lastDays(days: number, now = new Date()): { start: IsoDate; end: IsoDate } {
  const start = new Date(now);
  start.setDate(start.getDate() + 1 - days);
  return { start: isoDate(start), end: isoDate(now) };
}
