import { CalendarDate } from "@internationalized/date";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { countDays, lastDays, periodQuery } from "./period";

beforeEach(() => void vi.useFakeTimers({ toFake: ["Date"] }));
afterEach(() => void vi.useRealTimers());

describe("the last days", () => {
  it.each([
    [1, "2026-12-23"],
    [7, "2026-12-17"],
    [30, "2026-11-24"]
  ])("are %i with today", (count, first) => {
    vi.setSystemTime("2026-12-23T12:00:00Z");
    const period = lastDays(count);
    expect([period.start, period.end].map(String)).toEqual([first, "2026-12-23"]);
    expect(countDays(period)).toBe(count);
  });

  it("end today also right after midnight on the first day of a month", () => {
    vi.setSystemTime(new Date(2027, 0, 1, 0, 30));
    expect(lastDays(1).end.toString()).toBe("2027-01-01");
  });
});

it("asks for a period until the midnight after its last day", () => {
  const period = { start: new CalendarDate(2026, 12, 25), end: new CalendarDate(2026, 12, 31) };
  expect(periodQuery(period)).toEqual({ startDate: "2026-12-25", endDate: "2027-01-01" });
});

it("counts the days of a period across a change of the clocks", () => {
  const period = { start: new CalendarDate(2026, 10, 24), end: new CalendarDate(2026, 10, 26) };
  expect(countDays(period)).toBe(3);
});
