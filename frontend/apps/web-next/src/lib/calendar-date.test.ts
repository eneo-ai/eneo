import { afterEach, describe, expect, it, vi } from "vitest";
import { dayEnd, dayStart, formatCalendarDate, isoDate, lastDays, nextDay } from "./calendar-date";

afterEach(() => vi.unstubAllEnvs());

it("writes local calendar dates and steps over month ends", () => {
  expect(isoDate(new Date(2026, 9, 2))).toBe("2026-10-02");
  expect(nextDay("2026-10-31")).toBe("2026-11-01");
  expect(nextDay("2028-02-28")).toBe("2028-02-29");
  expect(nextDay("0999-12-31")).toBe("1000-01-01");
});

describe("a calendar date as the instants a server compares", () => {
  it.each([
    ["Europe/Stockholm", "2026-12-22", "2026-12-21T23:00:00.000Z", "2026-12-22T22:59:59.999999Z"],
    ["Europe/Stockholm", "2026-07-01", "2026-06-30T22:00:00.000Z", "2026-07-01T21:59:59.999999Z"],
    // 23 and 25 hours long
    ["Europe/Stockholm", "2026-03-29", "2026-03-28T23:00:00.000Z", "2026-03-29T21:59:59.999999Z"],
    ["Europe/Stockholm", "2026-10-25", "2026-10-24T22:00:00.000Z", "2026-10-25T22:59:59.999999Z"],
    ["America/New_York", "2026-12-22", "2026-12-22T05:00:00.000Z", "2026-12-23T04:59:59.999999Z"],
    // Summer time starts at midnight there: the day starts at one.
    ["Africa/Cairo", "2026-04-23", "2026-04-22T22:00:00.000Z", "2026-04-23T21:59:59.999999Z"],
    ["Africa/Cairo", "2026-04-24", "2026-04-23T22:00:00.000Z", "2026-04-24T20:59:59.999999Z"],
    // The first and last years an address can name
    ["Europe/Stockholm", "9999-12-31", "9999-12-30T23:00:00.000Z", "9999-12-31T22:59:59.999999Z"],
    ["UTC", "0001-01-01", "0001-01-01T00:00:00.000Z", "0001-01-01T23:59:59.999999Z"]
  ] as const)("in %s, %s", (zone, date, start, end) => {
    vi.stubEnv("TZ", zone);
    expect(dayStart(date)).toBe(start);
    expect(dayEnd(date)).toBe(end);
  });
});

describe("formatCalendarDate", () => {
  it.each(["America/Los_Angeles", "Pacific/Kiritimati"])(
    "shows the calendar day itself in %s",
    (zone) => {
      vi.stubEnv("TZ", zone);
      // The zone is in effect: hours away from UTC.
      expect(Math.abs(new Date("2026-03-01T00:00:00Z").getTimezoneOffset())).toBeGreaterThan(400);

      expect(formatCalendarDate("2026-03-01", "en-GB", { day: "numeric", month: "long" })).toBe(
        "1 March"
      );
      expect(formatCalendarDate("2026-03-01", "sv", { dateStyle: "long" })).toBe("1 mars 2026");
    }
  );

  it("gives an invalid date back as it is", () => {
    expect(formatCalendarDate("2026-02-30", "sv", { dateStyle: "long" })).toBe("2026-02-30");
  });
});

it("counts today as one of the last days", () => {
  const now = new Date(2026, 11, 24, 15);
  expect(lastDays(1, now)).toEqual({ start: "2026-12-24", end: "2026-12-24" });
  expect(lastDays(7, now)).toEqual({ start: "2026-12-18", end: "2026-12-24" });
  expect(lastDays(30, now)).toEqual({ start: "2026-11-25", end: "2026-12-24" });
});
