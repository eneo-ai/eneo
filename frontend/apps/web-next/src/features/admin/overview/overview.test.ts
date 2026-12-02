import { describe, expect, it } from "vitest";
import type { IsoDate } from "@/lib/calendar-date";
import { overviewQuestionsRange, overviewWeeks, questionsPerDay } from "./overview";

const NOW = new Date(2026, 10, 30, 15, 0, 0);

describe("overviewWeeks", () => {
  it("is four seven-day periods ending today, oldest first, with no day twice", () => {
    expect(overviewWeeks(NOW)).toEqual([
      { start: "2026-11-03", end: "2026-11-09" },
      { start: "2026-11-10", end: "2026-11-16" },
      { start: "2026-11-17", end: "2026-11-23" },
      { start: "2026-11-24", end: "2026-11-30" }
    ]);
  });
});

describe("questionsPerDay", () => {
  it("gives every day of the period its count, the days without questions too", () => {
    const range = overviewQuestionsRange(NOW);
    expect(range).toEqual({ start: "2026-11-24", end: "2026-11-30" });
    const at = (day: number, hour: number) => new Date(2026, 10, day, hour).toISOString();
    const days = questionsPerDay(
      {
        assistants: [],
        sessions: [],
        // Two hours of one day add up.
        questions: [
          { created_at: at(30, 9), count: 3 },
          { created_at: at(30, 14), count: 2 },
          { created_at: at(27, 10), count: 4 }
        ]
      },
      range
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
    expect(days.map((day) => day.count)).toEqual([0, 0, 0, 4, 0, 0, 5]);
  });
});
