import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";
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
vi.mock("./InteractiveGraph.svelte", () => ({ default: () => {} }));

import InsightsPage from "./+page.svelte";

const DAY = 24 * 60 * 60 * 1000;
/** The figures for a period are its number of days, so that one is told from another. */
const days = (start: string, end: string) =>
  Math.round((Date.parse(end) - Date.parse(start)) / DAY) - 1;

const usage = (count: number) => ({
  assistants: [],
  sessions: [{ count, created_at: null }],
  questions: []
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

/** Held back until the test lets the answer come. */
function hold(request: Mock, answer: unknown) {
  let come!: () => void;
  request.mockReturnValueOnce(new Promise((resolve) => (come = () => resolve(answer))));
  return () => come();
}

beforeEach(async () => {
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

describe("figures on the insights page", () => {
  it("are those for the period that is chosen", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));

    await preset("7d").click();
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

  it("are not asked for with every digit of a date that is typed", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));

    await page.getByRole("spinbutton").first().click();
    await userEvent.keyboard("{ArrowUp}{ArrowUp}{ArrowUp}");
    await settled();
    for (const request of Object.values(api)) expect(request).toHaveBeenCalledOnce();

    await vi.waitFor(() => expect(api.getSummary).toHaveBeenCalledTimes(2));
    await settled();
    for (const request of Object.values(api)) expect(request).toHaveBeenCalledTimes(2);
  });
});

describe("a comparison with the period before", () => {
  const trend = () =>
    page
      .getByText(m.conversations_started(), { exact: true })
      .element()
      .closest(".stat-card")
      ?.querySelector(".trend-badge")
      ?.textContent?.trim();

  it("counts as many days as the period has", async () => {
    openInsights();
    await vi.waitFor(() => expect(figures()).toEqual(["30", "30", "30", "30"]));
    api.getAggregated.mockResolvedValueOnce(usage(20));

    await compare.click();

    await vi.waitFor(() => expect(trend()).toBe("50%"));
    const [[chosen], [before]] = api.getAggregated.mock.calls;
    expect(before.end).toBe(chosen.start);
    expect(days(before.start, before.end)).toBe(days(chosen.start, chosen.end));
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
