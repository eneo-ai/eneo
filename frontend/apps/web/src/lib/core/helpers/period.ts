import { getLocalTimeZone, today, type CalendarDate } from "@internationalized/date";

/** From the first to the last of its days, both included. */
export type Period = { start: CalendarDate; end: CalendarDate };

/** The last `count` days, today included. */
export function lastDays(count: number): Period {
  const end = today(getLocalTimeZone());
  return { start: end.subtract({ days: count - 1 }), end };
}

/** For an endpoint that reads a date as its midnight, so the end is the day after the last one. */
export function periodQuery({ start, end }: Period) {
  return { startDate: start.toString(), endDate: end.add({ days: 1 }).toString() };
}

/** One when the period begins and ends on the same day. */
export function countDays({ start, end }: Period): number {
  return end.compare(start) + 1;
}
