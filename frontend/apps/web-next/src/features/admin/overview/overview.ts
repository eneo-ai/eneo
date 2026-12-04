import type { EneoClient } from "@/lib/api/browser";
import { isoDate, type IsoDate } from "@/lib/calendar-date";
import { crawlerOverviewQueryOptions } from "@/features/admin/crawler/crawler";
import {
  groupedInsightSeries,
  insightActivityQueryOptions,
  insightAggregatedQueryOptions,
  insightPeriod,
  shiftInsightDate,
  type MetadataStatisticsAggregated
} from "@/features/admin/insights/insights";
import { insightRangeOfDays, type InsightRange } from "@/features/insights/insights-range";
import { tokenUsageQueryOptions } from "@/features/admin/usage/usage";
import { adminUsersQueryOptions } from "@/features/admin/users/users";

/**
 * The admin landing's queries. Each reuses the query of the page its card
 * links to, so the cache entry is shared and that page opens with its data
 * already there.
 */

/** Active users: the first page the Användare page shows, whose metadata carries the counts. */
export function overviewUsersQueryOptions(api: EneoClient) {
  return adminUsersQueryOptions(api, { page: 1, stateFilter: "active", search: "" });
}

/** Token usage over the last 30 days (the Användning page's overview query). */
export function overviewUsageQueryOptions(api: EneoClient) {
  return tokenUsageQueryOptions(api);
}

/** The crawler's tenant-wide totals and scheduler health; one row, the landing needs the summary only. */
export function overviewCrawlerQueryOptions(api: EneoClient) {
  return crawlerOverviewQueryOptions(api, { view: "active", limit: 1 });
}

/** The weeks the active-users bars cover. */
export const OVERVIEW_WEEKS = 4;
/** The days the questions card covers, today included. */
export const OVERVIEW_QUESTION_DAYS = 7;

/**
 * The last four weeks as seven-day periods ending today, oldest first. Whole
 * periods instead of calendar weeks: a calendar week still running would
 * always look like a drop.
 */
export function overviewWeeks(now = new Date()): InsightRange[] {
  const today = isoDate(now);
  return Array.from({ length: OVERVIEW_WEEKS }, (_, index) => {
    const end = shiftInsightDate(today, -7 * (OVERVIEW_WEEKS - 1 - index));
    return { start: shiftInsightDate(end, -6), end };
  });
}

/** Users with a conversation in a period: the Insikter page's activity query, so its cache is shared. */
export function overviewActiveUsersQueryOptions(api: EneoClient, week: InsightRange) {
  return insightActivityQueryOptions(api, insightPeriod(week));
}

/** The last seven days, today included. */
export function overviewQuestionsRange(now = new Date()): InsightRange {
  return insightRangeOfDays(OVERVIEW_QUESTION_DAYS - 1, now);
}

/** Questions to assistants and group chats over a period, in hourly counts (the Insikter page's query). */
export function overviewQuestionsQueryOptions(api: EneoClient, range: InsightRange) {
  return insightAggregatedQueryOptions(api, insightPeriod(range));
}

/** The questions of each day in `range`, days without any included, oldest first. */
export function questionsPerDay(
  data: MetadataStatisticsAggregated,
  range: InsightRange
): { date: IsoDate; count: number }[] {
  const counts = new Map(
    groupedInsightSeries(data, "date").map((row) => [row.date, row.questions])
  );
  const days: { date: IsoDate; count: number }[] = [];
  for (let date = range.start; date <= range.end; date = shiftInsightDate(date, 1)) {
    days.push({ date, count: counts.get(date) ?? 0 });
  }
  return days;
}
