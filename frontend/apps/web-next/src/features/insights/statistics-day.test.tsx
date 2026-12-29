// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderHookInApp, testAppContext, testQueryClient } from "@/test/render";
import { clockIn, readStatisticsToday, useStatisticsToday } from "./statistics-day";

describe("clockIn", () => {
  it.each([
    // Winter and summer time, on either side of midnight.
    ["Europe/Stockholm", "2026-12-21T22:59:59Z", "2026-12-21", 23],
    ["Europe/Stockholm", "2026-12-21T23:00:00Z", "2026-12-22", 0],
    ["Europe/Stockholm", "2026-06-30T21:59:59Z", "2026-06-30", 23],
    ["Europe/Stockholm", "2026-06-30T22:00:00Z", "2026-07-01", 0],
    // 02:00 does not exist on the first day; on the second it comes twice.
    ["Europe/Stockholm", "2026-03-29T01:00:00Z", "2026-03-29", 3],
    ["Europe/Stockholm", "2026-10-25T00:30:00Z", "2026-10-25", 2],
    ["Europe/Stockholm", "2026-10-25T01:30:00Z", "2026-10-25", 2],
    ["Asia/Kathmandu", "2026-12-21T18:15:00Z", "2026-12-22", 0]
  ])("shows %s the date and the hour at %s", (timeZone, instant, date, hour) => {
    expect(clockIn(timeZone)(new Date(instant))).toEqual({ date, hour });
  });
});

describe("today", () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ["Date"] }));
  afterEach(() => vi.useRealTimers());

  // The tests' own clock is Indian (test/time-zone.test.ts): there it is already the 23rd.
  it.each([
    ["2026-12-22T22:59:00Z", "2026-12-22"],
    ["2026-12-22T23:00:00Z", "2026-12-23"]
  ])("is the installation's day, not the viewer's, at %s", async (now, today) => {
    vi.setSystemTime(now);
    const { settings } = testAppContext();
    const queryClient = testQueryClient();
    queryClient.setQueryData(["settings"], settings);

    expect(renderHookInApp(() => useStatisticsToday()).result.current).toBe(today);
    await expect(readStatisticsToday(queryClient)).resolves.toBe(today);
  });
});
