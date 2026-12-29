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
    const period = lastDays(count, "Europe/Stockholm");
    expect([period.start, period.end].map(String)).toEqual([first, "2026-12-23"]);
    expect(countDays(period)).toBe(count);
  });

  it.each([
    ["Europe/Stockholm", "2026-12-31T22:59:00Z", "2026-12-31"],
    ["Europe/Stockholm", "2026-12-31T23:00:00Z", "2027-01-01"],
    ["Europe/Stockholm", "2026-06-30T22:00:00Z", "2026-07-01"],
    ["America/New_York", "2026-12-31T23:00:00Z", "2026-12-31"]
  ])("end on the day it is in %s at %s", (timeZone, now, today) => {
    vi.setSystemTime(now);
    expect(lastDays(1, timeZone).end.toString()).toBe(today);
  });
});

it("asks for a period until the day after its last day", () => {
  const period = { start: new CalendarDate(2026, 12, 25), end: new CalendarDate(2026, 12, 31) };
  expect(periodQuery(period)).toEqual({ startDate: "2026-12-25", endDate: "2027-01-01" });
});

it("counts the days of a period across a change of the clocks", () => {
  const period = { start: new CalendarDate(2026, 10, 24), end: new CalendarDate(2026, 10, 26) };
  expect(countDays(period)).toBe(3);
});
