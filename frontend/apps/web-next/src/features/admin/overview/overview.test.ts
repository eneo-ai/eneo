import { describe, expect, it } from "vitest";
import type { IsoDate } from "@/lib/calendar-date";
import { overviewQuestionsRange, overviewWeeks, questionsPerDay } from "./overview";

const TODAY = "2026-11-30";

describe("overviewWeeks", () => {
  it("is four seven-day periods ending today, oldest first, with no day twice", () => {
    expect(overviewWeeks(TODAY)).toEqual([
      { start: "2026-11-03", end: "2026-11-09" },
      { start: "2026-11-10", end: "2026-11-16" },
      { start: "2026-11-17", end: "2026-11-23" },
      { start: "2026-11-24", end: "2026-11-30" }
    ]);
  });
});

describe("questionsPerDay", () => {
  it("gives every day of the period its count, the days without questions too", () => {
    const range = overviewQuestionsRange(TODAY);
    expect(range).toEqual({ start: "2026-11-24", end: "2026-11-30" });
    const days = questionsPerDay(
      {
        assistants: [],
        sessions: [],
        // The first and the last hour of one day add up, and the hour before it is another's.
        questions: [
          { created_at: "2026-11-29T23:00:00Z", count: 3 },
          { created_at: "2026-11-30T22:00:00Z", count: 2 },
          { created_at: "2026-11-26T22:00:00Z", count: 4 }
        ]
      },
      range,
      "Europe/Stockholm"
    );
    expect(days.map((day) => day.date)).toEqual<IsoDate[]>([
      "2026-11-24",
      "2026-11-25",
      "2026-11-26",
      "2026-11-27",
      "2026-11-28",
      "2026-11-29",
      "2026-11-30"
    ]);
    expect(days.map((day) => day.count)).toEqual([0, 0, 4, 0, 0, 0, 5]);
  });
});
