import { calendarDate, type IsoDate } from "@/lib/calendar-date";
import { insightRangeOfDays, type InsightRange } from "@/features/insights/insights-range";

export type AssistantInsightView = {
  range: InsightRange;
  includeFollowups: boolean;
  tab: "chat" | "questions";
};

type SearchReader = Pick<URLSearchParams, "get">;

/** The period the search names, or null: a date is missing or wrong, or they are the wrong way round. */
function readRange(params: SearchReader): InsightRange | null {
  const from = calendarDate(params.get("from"));
  const to = calendarDate(params.get("to"));
  return from && to && from <= to ? { start: from as IsoDate, end: to as IsoDate } : null;
}

function readFilters(params: SearchReader): Omit<AssistantInsightView, "range"> {
  return {
    includeFollowups: params.get("followups") !== "false",
    tab: params.get("tab") === "questions" ? "questions" : "chat"
  };
}

/** What the page shows for a search; without a period, the last 30 days. */
export function readAssistantInsightView(
  params: SearchReader,
  today: IsoDate
): AssistantInsightView {
  return { range: readRange(params) ?? insightRangeOfDays(30, today), ...readFilters(params) };
}

export function assistantInsightViewSearch(view: AssistantInsightView, current = ""): string {
  const params = new URLSearchParams(current);
  params.set("from", view.range.start);
  params.set("to", view.range.end);
  params.set("followups", String(view.includeFollowups));
  params.set("tab", view.tab);
  return `?${params.toString()}`;
}

/**
 * Router search values are flat strings (or repeated strings), just like URLSearchParams.
 * A period that is missing or wrong is left out: the page chooses its own, once
 * the settings say which day it is where the installation is.
 */
export function validateAssistantInsightSearch(search: Record<string, unknown>) {
  const params: SearchReader = {
    get: (key) => {
      const value = search[key];
      const first = Array.isArray(value) ? value[0] : value;
      return typeof first === "string" ? first : null;
    }
  };
  const range = readRange(params);
  const { includeFollowups, tab } = readFilters(params);
  return {
    from: range?.start,
    to: range?.end,
    followups: String(includeFollowups),
    tab
  };
}
