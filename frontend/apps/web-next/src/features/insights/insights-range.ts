import { dayStart, isoDate, nextDay, type IsoDate } from "@/lib/calendar-date";
import type { ChatPartner } from "@/lib/chat/types";

/** The period insights cover: whole local days, both ends included. */
export type InsightRange = { start: IsoDate; end: IsoDate };

export const DEFAULT_INSIGHT_DAYS = 30;
export const INSIGHT_PRESET_DAYS = [7, 30, 90] as const;

function shiftDays(date: Date, days: number): Date {
  const shifted = new Date(date);
  shifted.setDate(shifted.getDate() + days);
  return shifted;
}

/** The last `days` days up to and including today. */
export function insightRangeOfDays(days: number, now = new Date()): InsightRange {
  return { start: isoDate(shiftDays(now, 1 - days)), end: isoDate(now) };
}

/**
 * The query parameters of the insight endpoints for a range. The end day is
 * included as a whole: the exclusive bound is the next day at 00:00, as the
 * Svelte app sends it (the backend reads a bare date as midnight).
 */
export function insightRangeParams(range: InsightRange): {
  /** Statistics: instants. */
  startTime: string;
  endTime: string;
  /** Sessions and analysis questions: calendar dates. */
  fromDate: IsoDate;
  toDate: IsoDate;
} {
  const toDate = nextDay(range.end);
  return {
    startTime: dayStart(range.start),
    endTime: dayStart(toDate),
    fromDate: range.start,
    toDate
  };
}

/** Which partner the insight endpoints are asked about. */
export function insightPartnerQuery(partner: Pick<ChatPartner, "type" | "id">): {
  assistant_id?: string;
  group_chat_id?: string;
} {
  if (partner.type === "group-chat") return { group_chat_id: partner.id };
  return { assistant_id: partner.id };
}
