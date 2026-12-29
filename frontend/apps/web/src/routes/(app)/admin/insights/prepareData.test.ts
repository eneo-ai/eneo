import { CalendarDate } from "@internationalized/date";
import { expect, it } from "vitest";
import { prepareData } from "./prepareData";

// Away from the zone the tests run in, wherever that is.
const TIME_ZONE = "America/New_York";
const december = (day: number) => new CalendarDate(2026, 12, day);
const period = { start: december(20), end: december(22) };

const counted = (created_at: string, count: number) => ({ created_at, count });
const prepared = (sessions: { created_at: string; count: number }[]) =>
  prepareData({ sessions, questions: [], assistants: [] }, period, TIME_ZONE);
const bars = ({ dataset }: { dataset: Record<string, unknown>[] }) =>
  (dataset[0].source as { created_at: string; count: number }[]).map((bar) => [
    bar.created_at,
    bar.count
  ]);

it("counts each hour on the day, the weekday and the hour it was in the time zone", () => {
  // Tuesday the 22nd begins at 05:00 UTC there.
  const chart = prepared([
    counted("2026-12-22T04:00:00Z", 2),
    counted("2026-12-22T05:00:00Z", 3),
    counted("2026-12-23T04:00:00Z", 4)
  ]);

  expect(bars(chart.byDate)).toEqual([
    ["2026-12-21", 2],
    ["2026-12-22", 7]
  ]);
  expect(bars(chart.byWeekday)).toEqual([
    ["0", 2],
    ["1", 7]
  ]);
  expect(bars(chart.byHour)).toEqual([
    ["0", 3],
    ["23", 6]
  ]);
});

it("has room for the first and the last bar, and names each day where ECharts puts it", () => {
  const { xAxis } = prepared([counted("2026-12-20T12:00:00Z", 1)]).byDate;
  const { min, max, axisLabel } = xAxis as {
    min: string;
    max: string;
    axisLabel: { formatter: (value: number) => string };
  };

  expect([min, max]).toEqual(["2026-12-19", "2026-12-23"]);
  // ECharts reads a date as midnight in the browser.
  expect(axisLabel.formatter(new Date(2026, 11, 22).getTime())).toBe("22 dec");
});
