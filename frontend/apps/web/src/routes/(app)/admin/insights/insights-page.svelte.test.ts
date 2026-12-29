import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import "../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

vi.mock("$app/navigation", () => ({
  goto: vi.fn(),
  afterNavigate: vi.fn(),
  beforeNavigate: vi.fn(),
  replaceState: vi.fn()
}));
vi.mock("$app/state", () => ({
  page: { url: new URL("https://eneo.test/admin/insights"), state: {} }
}));
vi.mock("$app/stores", async () => {
  const { readable } = await import("svelte/store");
  return { page: readable({ url: new URL("https://eneo.test/admin/insights"), state: {} }) };
});
const api = vi.hoisted(() => ({
  getAggregated: vi.fn(),
  getAssistantActivity: vi.fn(),
  getSummary: vi.fn()
}));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({
    analytics: {
      getAggregated: api.getAggregated,
      getAssistantActivity: api.getAssistantActivity
    },
    usage: { tokens: { getSummary: api.getSummary } }
  })
}));
const settings = vi.hoisted(() => ({ default_timezone: "" }));
vi.mock("$lib/core/AppContext", () => ({ getAppContext: () => ({ settings }) }));
const chart = vi.hoisted(() => ({}) as { props: { config: { options: ChartOptions } } });
type ChartOptions = {
  dataset: [
    { source: { type: string; created_at: string }[] },
    { transform: { config: { value: string } } }
  ];
};
vi.mock("$lib/components/chart/index.js", () => ({
  Root: (_: unknown, props: typeof chart.props) => void (chart.props = props)
}));

import InsightsPage from "./+page.svelte";

const DAY = 24 * 60 * 60 * 1000;
/** The figures for a period are its number of days, so that one is told from another. */
const days = (start: string, end: string) => (Date.parse(end) - Date.parse(start)) / DAY;

const usage = (count: number) => ({
  assistants: [],
  sessions: [{ count, created_at: "2026-12-23T09:00:00Z" }],
  questions: [{ count, created_at: "2026-12-23T09:00:00Z" }]
});
const activity = (count: number) => ({
  active_assistant_count: count,
  total_trackable_assistants: 0,
  active_assistant_pct: 0,
  active_user_count: count
});
const tokens = (count: number) => ({
  total_token_usage: count,
  total_input_token_usage: 0,
  total_output_token_usage: 0
});

function openInsights() {
  const { container } = render(InsightsPage);
  container.style.cssText = "display: flex; height: 100dvh; width: 100%;";
  return container;
}

const preset = (name: "7d" | "30d" | "90d") => page.getByRole("button", { name, exact: true });
const compare = page.getByRole("button", { name: m.compare(), exact: true });
const header = () => document.querySelector(".stat-card-header")?.textContent?.trim();
const retry = page.getByRole("button", { name: m.retry(), exact: true });
const settled = () => new Promise((resolve) => setTimeout(resolve, 50));

/** The figure on the card with this heading. */
const figure = (heading: string) =>
  page
    .getByText(heading, { exact: true })
    .element()
    .closest(".stat-card")
    ?.querySelector(".stat-number")
    ?.textContent?.trim();
const figures = () =>
  [m.conversations_started(), m.active_users(), m.active_assistants(), m.tokens()].map(figure);

/** What the chart is told to draw, and the days, weekdays or hours that it has figures for. */
const drawn = () => {
  const [{ source }, { transform }] = chart.props.config.options.dataset;
  const { value } = transform.config;
  return [value, ...source.filter(({ type }) => type === value).map((row) => row.created_at)];
};

/** Presses keys in one part of the first day of the period. */
async function typeStart(part: "year" | "month" | "day", keys: string) {
  document.querySelector<HTMLElement>(`[role="spinbutton"][data-segment="${part}"]`)!.focus();
  await userEvent.keyboard(keys);
}

/** Held back until the test lets the answer come. */
function hold(request: Mock, answer: unknown) {
  let come!: () => void;
  request.mockReturnValueOnce(new Promise((resolve) => (come = () => resolve(answer))));
  return () => come();
}

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-23T12:00:00Z") });
  settings.default_timezone = "Europe/Stockholm";
  await page.viewport(1400, 900);
  api.getAggregated.mockReset();
  api.getAggregated.mockImplementation(async ({ start, end }) => usage(days(start, end)));
  api.getAssistantActivity.mockReset();
  api.getAssistantActivity.mockImplementation(async ({ start, end }) => activity(days(start, end)));
  api.getSummary.mockReset();
  api.getSummary.mockImplementation(async ({ startDate, endDate }) =>
    tokens(days(startDate, endDate))
  );
});

afterEach(() => void vi.useRealTimers());

describe("figures on the insights page", () => {
  it("are those for the period that is chosen", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));

    await preset("7d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));
  });

  it.each([
    { timeZone: "Europe/Stockholm", first: "17/12", last: "23/12", start: 17, end: 24 },
    // The 24th there already, but not in the browser.
    { timeZone: "Pacific/Kiritimati", first: "18/12", last: "24/12", start: 18, end: 25 }
  ])("cover the days that the page names, in $timeZone", async (period) => {
    settings.default_timezone = period.timeZone;
    openInsights();
    await preset("7d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));

    const { first, last } = period;
    expect(header()).toContain(m.insights_period_many({ count: 7, start: first, end: last }));
    const [start, end] = [period.start, period.end].map((day) => `2026-12-${day}`);
    expect(api.getAggregated).toHaveBeenLastCalledWith({ start, end });
    expect(api.getAssistantActivity).toHaveBeenLastCalledWith({ start, end });
    expect(api.getSummary).toHaveBeenLastCalledWith({ startDate: start, endDate: end });
  });

  it("are for one day when the period begins and ends on it", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));

    // From 24 November to 23 December.
    await typeStart("day", "{ArrowDown}");
    await typeStart("month", "{ArrowUp}");

    await vi.waitFor(() => expect(figures()).toEqual(["1", "1", "1", "1"]));
    expect(header()).toContain(m.insights_period_one({ date: "23/12" }));
  });

  it("are not shown for the period before while the new ones are loaded", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    const answers = [
      hold(api.getAggregated, usage(7)),
      hold(api.getAssistantActivity, activity(7)),
      hold(api.getSummary, tokens(7))
    ];

    await preset("7d").click();
    await vi.waitFor(() => expect(api.getAggregated).toHaveBeenCalledTimes(2));
    await settled();
    expect(document.querySelectorAll(".stat-number")).toHaveLength(0);

    answers.forEach((answer) => answer());
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));
  });

  it("are not replaced by late answers for a period that was chosen before", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    const late = [
      hold(api.getAggregated, usage(90)),
      hold(api.getAssistantActivity, activity(90)),
      hold(api.getSummary, tokens(90))
    ];

    await preset("90d").click();
    await vi.waitFor(() => expect(api.getAggregated).toHaveBeenCalledTimes(2));
    await preset("7d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));
    late.forEach((answer) => answer());
    await settled();

    expect(figures()).toEqual(["7", "7", "7", "7"]);
  });

  it("are asked for once when an earlier period is chosen again, and stay when late ones come", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    const late = hold(api.getAggregated, usage(90));

    await preset("90d").click();
    await vi.waitFor(() => expect(api.getAggregated).toHaveBeenCalledTimes(2));
    await preset("30d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    late();
    await settled();

    expect(figures()).toEqual(["30", "30", "30", "30"]);
    for (const request of Object.values(api)) expect(request).toHaveBeenCalledTimes(2);
  });

  it("are asked for again when the period is chosen again before its answer has come", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    const late = hold(api.getAggregated, usage(90));

    await preset("7d").click();
    await vi.waitFor(() => expect(api.getAggregated).toHaveBeenCalledTimes(2));
    await preset("30d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    await preset("7d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));

    // Nor is the late one what is shown the next time.
    late();
    await settled();
    await preset("30d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    await preset("7d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));
    expect(api.getAggregated).toHaveBeenCalledTimes(3);
  });

  it("are the ones that were asked for last when an earlier answer comes before them", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    const earlier = hold(api.getAggregated, usage(6));
    const last = hold(api.getAggregated, usage(7));
    await preset("7d").click();
    await vi.waitFor(() => expect(api.getAggregated).toHaveBeenCalledTimes(2));
    await preset("30d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    await preset("7d").click();
    await vi.waitFor(() => expect(api.getAggregated).toHaveBeenCalledTimes(3));

    earlier();
    await settled();
    last();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));

    // The next time too.
    await preset("30d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    await preset("7d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));
    expect(api.getAggregated).toHaveBeenCalledTimes(3);
  });

  it("are not asked for with every digit of a date that is typed", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));

    // The page's clock is the test's, so that a slow machine is not a slow typist.
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"], now: Date.now() });
    for (let digit = 1; digit <= 3; digit++) {
      await typeStart("day", "{ArrowUp}");
      vi.advanceTimersByTime(250);
    }
    for (const request of Object.values(api)) expect(request).toHaveBeenCalledOnce();

    await vi.waitFor(() => expect(figures()).toEqual(["27", "27", "27", "27"]));
    vi.advanceTimersByTime(1000);
    for (const request of Object.values(api)) expect(request).toHaveBeenCalledTimes(2);
  });

  it("are not asked for while the period begins after it ends", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));

    await typeStart("year", "{ArrowUp}");
    await new Promise((resolve) => setTimeout(resolve, 400));

    for (const request of Object.values(api)) expect(request).toHaveBeenCalledOnce();
    expect(header()).toContain(m.insights_period_many({ count: 30, start: "24/11", end: "23/12" }));
  });
});

describe("the chart on the insights page", () => {
  it("goes on showing what the person has chosen when the period is changed", async () => {
    openInsights();
    await vi.waitFor(() => expect(drawn()).toEqual(["sessions", "2026-12-23"]));

    await page.getByRole("button", { name: m.new_questions(), exact: true }).click();
    await page.getByRole("button", { name: m.by_hour(), exact: true }).click();
    // Ten o'clock in Sweden.
    await vi.waitFor(() => expect(drawn()).toEqual(["questions", "10"]));

    const answer = hold(api.getAggregated, usage(7));
    await preset("7d").click();
    await expect
      .element(page.getByRole("button", { name: m.by_hour(), exact: true }))
      .not.toBeInTheDocument();
    answer();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));
    expect(drawn()).toEqual(["questions", "10"]);
  });
});

describe("a comparison with the period before", () => {
  const trend = () =>
    page
      .getByText(m.conversations_started(), { exact: true })
      .query()
      ?.closest(".stat-card")
      ?.querySelector(".trend-badge")
      ?.textContent?.trim();

  it("counts as many days as the period has", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    api.getAggregated.mockResolvedValueOnce(usage(20));

    await compare.click();

    await vi.waitFor(() => expect(trend()).toBe("50%"));
    const [[chosen], [before]] = api.getAggregated.mock.calls;
    expect(chosen).toEqual({ start: "2026-11-24", end: "2026-12-24" });
    // The end is left out, so nothing is counted in both.
    expect(before).toEqual({ start: "2026-10-25", end: "2026-11-24" });
  });

  it("is not made between figures for two different choices", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    api.getAggregated.mockResolvedValueOnce(usage(20));
    await compare.click();
    await vi.waitFor(() => expect(trend()).toBe("50%"));

    const chosen = hold(api.getAggregated, usage(8));
    const before = hold(api.getAggregated, usage(4));
    await preset("7d").click();
    await vi.waitFor(() => expect(api.getAggregated).toHaveBeenCalledTimes(4));
    expect(trend()).toBeUndefined();
    chosen();
    await vi.waitFor(() => expect(figure(m.conversations_started())).toBe("8"));
    expect(trend()).toBeUndefined();
    before();
    await vi.waitFor(() => expect(trend()).toBe("100%"));
  });

  it("is asked for once when it cannot be made, and again when the person wants to", async () => {
    const container = openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    api.getAggregated.mockImplementation(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
      throw new Error("offline");
    });

    await compare.click();
    await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_compare_failed());
    await settled();
    expect(api.getAggregated).toHaveBeenCalledTimes(2);
    expect(figures()).toEqual(["30", "30", "30", "30"]);
    await expectNoAxeViolations(container);

    api.getAggregated.mockResolvedValueOnce(usage(20));
    await retry.click();
    await vi.waitFor(() => expect(trend()).toBe("50%"));
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
  });
});

describe("figures that could not be loaded", () => {
  it("can be asked for again, with the keyboard's place kept", async () => {
    api.getAggregated.mockRejectedValueOnce(new Error("offline"));
    api.getAggregated.mockRejectedValueOnce(new Error("offline"));
    const container = openInsights();

    await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_load_failed());
    await expectNoAxeViolations(container);
    (retry.element() as HTMLElement).focus();
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(api.getAggregated).toHaveBeenCalledTimes(2));
    await expect.element(retry).toHaveFocus();

    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    await expect.element(retry).not.toBeInTheDocument();
    await expect.element(page.getByRole("tabpanel")).toHaveFocus();
  });

  it.each([
    ["users", api.getAssistantActivity, ["30", "—", "—", "30"]],
    ["tokens", api.getSummary, ["30", "30", "30", "—"]]
  ])("can be asked for again when only those for %s are missing", async (_, request, shown) => {
    request.mockRejectedValueOnce(new Error("offline"));
    const container = openInsights();

    await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_some_failed());
    await vi.waitFor(() => expect(figures()).toEqual(shown));
    await expectNoAxeViolations(container);
    (retry.element() as HTMLElement).focus();
    await userEvent.keyboard("{Enter}");

    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
    await expect.element(page.getByRole("tabpanel")).toHaveFocus();
    expect(request).toHaveBeenCalledTimes(2);
    expect(api.getAggregated).toHaveBeenCalledOnce();
  });

  it("can be asked for again while others are still on their way", async () => {
    const offline = new Error("offline");
    api.getAssistantActivity.mockRejectedValueOnce(offline);
    api.getSummary.mockRejectedValueOnce(offline).mockRejectedValueOnce(offline);
    openInsights();
    await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_some_failed());
    const slow = hold(api.getAssistantActivity, activity(30));

    await retry.click();
    await vi.waitFor(() => expect(api.getSummary).toHaveBeenCalledTimes(2));
    await retry.click();

    await vi.waitFor(() => expect(figures()).toEqual(["30", undefined, undefined, "30"]));
    await expect.element(retry).toHaveAttribute("aria-busy", "true");
    expect(api.getAssistantActivity).toHaveBeenCalledTimes(2);
    slow();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
  });

  it("are all asked for again at once when none could be loaded", async () => {
    for (const request of Object.values(api)) {
      request.mockRejectedValueOnce(new Error("offline"));
    }
    openInsights();
    await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_load_failed());

    await retry.click();

    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
  });

  it("do not make the others newer than they are when they come later", async () => {
    const from = (time: string) => {
      const loaded = new Date(`2026-12-23T${time}:00Z`);
      vi.setSystemTime(loaded);
      return m.updated_at({
        time: loaded.toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" })
      });
    };
    const first = from("12:00");
    api.getAggregated.mockRejectedValueOnce(new Error("offline"));
    openInsights();
    await expect.element(page.getByRole("alert")).toBeVisible();
    await settled();

    from("12:30");
    await retry.click();
    await vi.waitFor(() => expect(header()).toContain(first));

    const second = from("12:45");
    await preset("7d").click();
    await vi.waitFor(() => expect(header()).toContain(second));
    await preset("30d").click();
    await vi.waitFor(() => expect(header()).toContain(first));
  });

  it("are not asked for again until the person wants to", async () => {
    api.getAggregated.mockRejectedValueOnce(new Error("offline"));
    openInsights();
    await expect.element(page.getByRole("alert")).toBeVisible();
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(api.getAggregated).toHaveBeenCalledOnce();

    await preset("7d").click();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));
  });

  it("do not leave another period's figures on the page", async () => {
    openInsights();
    await vi.waitFor(() => expect(figure(m.conversations_started())).toBe("30"));
    api.getAggregated.mockRejectedValueOnce(new Error("offline"));

    await preset("7d").click();
    await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_load_failed());
    await expect
      .element(page.getByText(m.conversations_started(), { exact: true }))
      .not.toBeInTheDocument();

    await retry.click();
    await vi.waitFor(() => expect(figures()).toEqual(["7", "7", "7", "7"]));
  });
});
