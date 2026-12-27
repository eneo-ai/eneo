import { today, type CalendarDate } from "@internationalized/date";

/** From the first to the last of its days, both included. */
export type Period = { start: CalendarDate; end: CalendarDate };

/**
 * The last `count` days, today included. Which day is today depends on the time zone:
 * statistics count the installation's days, `default_timezone` in the settings.
 */
export function lastDays(count: number, timeZone: string): Period {
  const end = today(timeZone);
  return { start: end.subtract({ days: count - 1 }), end };
}

/**
 * For the statistics, which read a date as its midnight where the installation is. They leave
 * the end out, so it is the day after the last one.
 */
export function periodQuery({ start, end }: Period) {
  return { startDate: start.toString(), endDate: end.add({ days: 1 }).toString() };
}

/** One when the period begins and ends on the same day. */
export function countDays({ start, end }: Period): number {
  return end.compare(start) + 1;
}
