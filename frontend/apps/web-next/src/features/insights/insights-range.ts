import { isoDate, type IsoDate } from "@/lib/calendar-date";
import type { ChatPartner } from "@/lib/chat/types";

/** The period insights cover: whole days where the installation is, both ends included. */
export type InsightRange = { start: IsoDate; end: IsoDate };

export const DEFAULT_INSIGHT_DAYS = 30;
export const INSIGHT_PRESET_DAYS = [7, 30, 90] as const;

function shiftDays(date: Date, days: number): Date {
  const shifted = new Date(date);
  shifted.setDate(shifted.getDate() + days);
  return shifted;
}

/** The last `days` days up to and including `today` (`useStatisticsToday`). */
export function insightRangeOfDays(days: number, today: IsoDate): InsightRange {
  return { start: isoDate(shiftDays(new Date(`${today}T00:00:00`), 1 - days)), end: today };
}

/** The date after `date`, as YYYY-MM-DD. */
export function nextDay(date: IsoDate): IsoDate {
  return isoDate(shiftDays(new Date(`${date}T00:00:00`), 1));
}

/**
 * The period a range asks the insight endpoints for, as dates: the backend
 * reads a date as the midnight it begins with where the installation is. It
 * leaves the end out, so the day after the last one is sent and the last day
 * counts as a whole.
 */
export function insightRangeParams(range: InsightRange): { fromDate: IsoDate; toDate: IsoDate } {
  return { fromDate: range.start, toDate: nextDay(range.end) };
}

/** Which partner the insight endpoints are asked about. */
export function insightPartnerQuery(partner: Pick<ChatPartner, "type" | "id">): {
  assistant_id?: string;
  group_chat_id?: string;
} {
  if (partner.type === "group-chat") return { group_chat_id: partner.id };
  return { assistant_id: partner.id };
}
