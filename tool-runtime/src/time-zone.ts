// The runtime knows nothing about a deployment, so the time zone a date is written in comes
// with the call (the X-Eneo-Time-Zone header). Without one, dates are those of UTC.

const ZONE_NAME = /^[A-Za-z][A-Za-z0-9_+-]*(\/[A-Za-z0-9_+-]+)*$/;

/** An IANA time zone name this runtime knows, or undefined for anything else. */
export function parseTimeZone(value: string | null | undefined): string | undefined {
  if (!value || value.length > 64 || !ZONE_NAME.test(value)) return undefined;
  try {
    new Intl.DateTimeFormat("en", { timeZone: value });
    return value;
  } catch {
    return undefined;
  }
}

/** The calendar date (YYYY-MM-DD) it is now in the time zone; in UTC without a known one. */
export function localDate(timeZone?: string, now: Date = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-u-ca-gregory-nu-latn", {
    timeZone: parseTimeZone(timeZone) ?? "UTC",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const part = (type: string) => parts.find((entry) => entry.type === type)!.value;
  return `${part("year")}-${part("month")}-${part("day")}`;
}
