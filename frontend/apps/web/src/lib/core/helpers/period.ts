import { getLocalTimeZone, today, type CalendarDate } from "@internationalized/date";

/** From the first to the last of its days, both included. */
export type Period = { start: CalendarDate; end: CalendarDate };

/** The last `count` days, today included. */
export function lastDays(count: number): Period {
  const end = today(getLocalTimeZone());
  return { start: end.subtract({ days: count - 1 }), end };
}

/** One when the period begins and ends on the same day. */
export function countDays({ start, end }: Period): number {
  return end.compare(start) + 1;
}
