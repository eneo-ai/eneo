import { resetLocalTimeZone, setLocalTimeZone } from "@internationalized/date";
import { afterEach, beforeEach, describe, expect, test } from "vitest";
import { serverFilters } from "./audit-period";

beforeEach(() => setLocalTimeZone("Europe/Stockholm"));
afterEach(() => resetLocalTimeZone());

describe("a period of whole days where the administrator is", () => {
  test.each([
    ["in winter", "2026-12-22", "2026-12-21T23:00:00.000Z", "2026-12-22T22:59:59.999999Z"],
    ["in summer", "2026-07-01", "2026-06-30T22:00:00.000Z", "2026-07-01T21:59:59.999999Z"],
    // 23 and 25 hours long
    ["into summer time", "2026-03-29", "2026-03-28T23:00:00.000Z", "2026-03-29T21:59:59.999999Z"],
    ["out of summer time", "2026-10-25", "2026-10-24T22:00:00.000Z", "2026-10-25T22:59:59.999999Z"]
  ])("%s", (_name, day, from_date, to_date) => {
    const dayAfter = `${day.slice(0, 8)}${String(Number(day.slice(8)) + 1).padStart(2, "0")}`;
    expect(serverFilters({ from_date: day, to_date: dayAfter })).toEqual({ from_date, to_date });
  });

  test("west of Greenwich", () => {
    setLocalTimeZone("America/New_York");
    expect(serverFilters({ from_date: "2026-12-22", to_date: "2026-12-23" })).toEqual({
      from_date: "2026-12-22T05:00:00.000Z",
      to_date: "2026-12-23T04:59:59.999999Z"
    });
  });
});

test("either end can be left out, and other filters are untouched", () => {
  const rest = { actions: ["user_created"], search: "faktura" };
  expect(serverFilters({ ...rest, from_date: "2026-12-22" })).toEqual({
    ...rest,
    from_date: "2026-12-21T23:00:00.000Z"
  });
  expect(serverFilters({ ...rest, to_date: "2026-12-23" })).toEqual({
    ...rest,
    to_date: "2026-12-22T22:59:59.999999Z"
  });
});

// Left out, they would show and export every entry. The server takes a point in
// time and refuses the others.
test.each(["2026-02-30", "igår", "2026-12-22T10:00:00Z"])(
  "%s reaches the server as it is",
  (text) => {
    expect(serverFilters({ from_date: text, to_date: text })).toEqual({
      from_date: text,
      to_date: text
    });
  }
);
