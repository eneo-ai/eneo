import { describe, expect, it } from "vitest";
import { isoDate } from "@/lib/calendar-date";
import {
  insightPartnerQuery,
  insightRangeOfDays,
  insightRangeParams,
  nextDay
} from "./insights-range";

describe("insight ranges", () => {
  it("writes local calendar dates and steps over month ends", () => {
    expect(isoDate(new Date(2026, 9, 2))).toBe("2026-10-02");
    expect(nextDay("2026-10-31")).toBe("2026-11-01");
    expect(nextDay("2028-02-28")).toBe("2028-02-29");
  });

  it("covers the last n days up to today", () => {
    expect(insightRangeOfDays(30, "2026-10-02")).toEqual({
      start: "2026-09-03",
      end: "2026-10-02"
    });
    expect(insightRangeOfDays(7, "2026-01-03")).toEqual({
      start: "2025-12-28",
      end: "2026-01-03"
    });
  });

  it.each([
    ["2026-09-02", "2026-10-02", "2026-10-03"],
    ["2026-12-31", "2026-12-31", "2027-01-01"],
    // The clocks change.
    ["2026-03-29", "2026-03-29", "2026-03-30"],
    ["2026-10-25", "2026-10-25", "2026-10-26"]
  ] as const)("asks for whole days, as dates: %s to %s", (start, end, dayAfter) => {
    expect(insightRangeParams({ start, end })).toEqual({ fromDate: start, toDate: dayAfter });
  });

  it("asks about the assistant or the group chat", () => {
    expect(insightPartnerQuery({ type: "assistant", id: "a" })).toEqual({ assistant_id: "a" });
    expect(insightPartnerQuery({ type: "group-chat", id: "g" })).toEqual({ group_chat_id: "g" });
  });
});
