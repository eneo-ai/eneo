import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import "../../../../app.css";
import { EneoError } from "@eneo/eneo-js";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

const url = vi.hoisted(() => new URL("https://eneo.test/admin/usage?tab=tokens"));
vi.mock("$app/navigation", () => ({
  goto: vi.fn(),
  afterNavigate: vi.fn(),
  beforeNavigate: vi.fn(),
  pushState: vi.fn(),
  replaceState: vi.fn()
}));
vi.mock("$app/state", () => ({ page: { url, state: {} } }));
vi.mock("$app/stores", async () => {
  const { readable } = await import("svelte/store");
  return { page: readable({ url, state: {}, params: { userId: "u1" } }) };
});
const api = vi.hoisted(() => ({
  getSummary: vi.fn(),
  getUsersSummary: vi.fn(),
  getUserSummary: vi.fn()
}));
const models = { completionModels: [], embeddingModels: [], transcriptionModels: [] };
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({ usage: { tokens: api }, models: { list: async () => models } })
}));

import { goto } from "$app/navigation";
import UsagePage from "./+page.svelte";
import UserPage from "./users/[userId]/+page.svelte";

type Range = { startDate: string; endDate: string };
/** The figures for a period are named after its number of days, so that one is told from another. */
const days = ({ startDate, endDate }: Range) =>
  (Date.parse(endDate) - Date.parse(startDate)) / (24 * 60 * 60 * 1000);

const byModel = (count: number, tokens = 100) => ({
  models: [
    {
      model_id: "m1",
      model_name: `model-${count}`,
      model_nickname: `model-${count}`,
      model_org: "OpenAI",
      input_token_usage: tokens,
      output_token_usage: 0,
      total_token_usage: tokens,
      request_count: 1
    }
  ],
  total_input_token_usage: tokens,
  total_output_token_usage: 0,
  total_token_usage: tokens
});
const user = (username: string, total_requests: number, tokens = 100) => ({
  user_id: "u1",
  username,
  email: "anna@example.se",
  total_input_tokens: tokens,
  total_output_tokens: 0,
  total_tokens: tokens,
  total_requests,
  models_used: []
});
const byUser = (count: number, tokens = 100) => ({
  users: [user(`user-${count}`, count, tokens)],
  total_users: 1,
  total_tokens: tokens
});
/** The figures for one user have the models with them, which the list leaves out. */
const oneUser = (count: number, tokens = 100) => ({
  user: { ...user("Anna", count, tokens), models_used: byModel(count, tokens).models }
});

/** Held back until the test lets the answer come. */
function hold(request: Mock, answer: unknown) {
  let come!: () => void;
  request.mockReturnValueOnce(new Promise((resolve) => (come = () => resolve(answer))));
  return () => come();
}

/** What the text on the page says about one kind of figures. */
const shown = (name: "model" | "user") => [
  ...new Set(document.body.innerText.match(new RegExp(`${name}-\\d+`, "g")))
];
const settled = () => new Promise((resolve) => setTimeout(resolve, 50));
const retry = page.getByRole("button", { name: m.retry(), exact: true });
/** Just under the limit for high use in 30 days, and over the one for 29. */
const nearTheLimit = 490_000;
const level = (name: string) => page.getByText(name, { exact: true });

/** The period begins on 24 November. Each press begins it a day later. */
async function beginLater(picker = 0) {
  const parts = document.querySelectorAll<HTMLElement>('[role="spinbutton"][data-segment="day"]');
  // Each picker has two dates.
  parts[picker * 2].focus();
  await userEvent.keyboard("{ArrowUp}");
}

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-23T12:00:00Z") });
  await page.viewport(1400, 900);
  vi.mocked(goto).mockReset();
  api.getSummary.mockReset().mockImplementation(async (range) => byModel(days(range)));
  api.getUsersSummary.mockReset().mockImplementation(async (range) => byUser(days(range)));
  api.getUserSummary.mockReset().mockImplementation(async (_, range) => oneUser(days(range)));
});

afterEach(() => void vi.useRealTimers());

const backendError = () =>
  new EneoError("Raw text from the backend", "RESPONSE", 400, 0, {}, { endpoint: "GET@/" });

describe("the usage of each model and user", () => {
  function openUsage() {
    const storageStats = { limit: 0, personal_used: 0, shared_used: 0, total_used: 0 };
    const data = { spaces: [], storageStats, tokenStats: byModel(30), models };
    const { container } = render(UsagePage, { data } as never);
    container.style.cssText = "display: flex; height: 100dvh; width: 100%;";
    return container;
  }

  it("begins with the figures that came with the page", async () => {
    openUsage();
    await vi.waitFor(() => expect(shown("model")).toEqual(["model-30"]));
    await vi.waitFor(() => expect(shown("user")).toEqual(["user-30"]));
    expect(api.getSummary).not.toHaveBeenCalled();
    expect(api.getUsersSummary).toHaveBeenCalledOnce();
  });

  it.each([
    ["model", 0, api.getSummary, byModel],
    ["user", 1, api.getUsersSummary, byUser]
  ] as const)("belongs to the period, whichever answer comes last: %s", async (...figures) => {
    const [name, picker, request, answer] = figures;
    openUsage();
    await vi.waitFor(() => expect(shown(name)).toEqual([`${name}-30`]));
    const asked = request.mock.calls.length;
    const late = hold(request, answer(29));

    await beginLater(picker);
    await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(asked + 1));
    await settled();
    expect(shown(name)).toEqual([]);

    await beginLater(picker);
    await vi.waitFor(() => expect(shown(name)).toEqual([`${name}-28`]));
    late();
    await settled();
    expect(shown(name)).toEqual([`${name}-28`]);
  });

  it.each([
    ["model", 0, api.getSummary],
    ["user", 1, api.getUsersSummary]
  ] as const)("can be asked for again when it could not be loaded: %s", async (...figures) => {
    const [name, picker, request] = figures;
    const container = openUsage();
    await vi.waitFor(() => expect(shown(name)).toEqual([`${name}-30`]));
    request.mockRejectedValueOnce(backendError());

    await beginLater(picker);

    await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_load_failed());
    expect(shown(name)).toEqual([]);
    expect(container.textContent).not.toContain("Raw text");
    await expectNoAxeViolations(container);
    (retry.element() as HTMLElement).focus();
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(shown(name)).toEqual([`${name}-29`]));
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
    await expect.element(page.getByRole("tabpanel")).toHaveFocus();
  });

  it.each([
    ["model", 0, api.getSummary],
    ["user", 1, api.getUsersSummary]
  ] as const)("is counted again when an earlier period is chosen again: %s", async (...figures) => {
    const [name, picker, request] = figures;
    openUsage();
    await vi.waitFor(() => expect(shown(name)).toEqual([`${name}-30`]));
    for (const count of [29, 28]) {
      await beginLater(picker);
      await vi.waitFor(() => expect(shown(name)).toEqual([`${name}-${count}`]));
    }
    const asked = request.mock.calls.length;

    await userEvent.keyboard("{ArrowDown}");

    await vi.waitFor(() => expect(shown(name)).toEqual([`${name}-29`]));
    expect(request).toHaveBeenCalledTimes(asked + 1);
  });

  it("is searched and sorted as before when the period is changed", async () => {
    openUsage();
    await vi.waitFor(() => expect(shown("model")).toEqual(["model-30"]));
    const search = page.getByRole("textbox", { name: m.ui_filter(), exact: true }).first();
    const sorted = () => document.querySelector('th[aria-sort="ascending"]')?.textContent?.trim();
    await search.fill("model");
    await page.getByRole("button", { name: m.total_tokens(), exact: true }).first().click();
    await vi.waitFor(() => expect(sorted()).toBe(m.total_tokens()));
    const answer = hold(api.getSummary, byModel(29));

    await beginLater();
    await vi.waitFor(() => expect(api.getSummary).toHaveBeenCalledOnce());
    await vi.waitFor(() => expect(shown("model")).toEqual([]));
    answer();

    await vi.waitFor(() => expect(shown("model")).toEqual(["model-29"]));
    await expect.element(search).toHaveValue("model");
    expect(sorted()).toBe(m.total_tokens());
  });

  it("is asked for once for a date, also when the person leaves the field", async () => {
    openUsage();
    await vi.waitFor(() => expect(shown("user")).toEqual(["user-30"]));
    await beginLater();
    await vi.waitFor(() => expect(shown("model")).toEqual(["model-29"]));

    await userEvent.keyboard("{Tab}{Tab}{Tab}{Tab}{Tab}{Tab}{Tab}");
    await new Promise((resolve) => setTimeout(resolve, 400));

    expect(api.getSummary).toHaveBeenCalledOnce();
    expect(shown("model")).toEqual(["model-29"]);
  });

  it("has a level for each user, which follows the number of days", async () => {
    api.getUsersSummary.mockImplementation(async (range) => byUser(days(range), nearTheLimit));
    openUsage();
    await expect.element(level(m.usage_level_medium())).toBeVisible();

    await beginLater(1);

    await expect.element(level(m.usage_level_high())).toBeVisible();
  });

  it("begins at the first page of another period, and leaves the person in the date", async () => {
    url.searchParams.set("page", "2");
    try {
      openUsage();
      await vi.waitFor(() => expect(shown("user")).toEqual(["user-30"]));
      expect(goto).not.toHaveBeenCalled();

      await beginLater(1);

      await vi.waitFor(() => expect(goto).toHaveBeenCalledOnce());
      const [address, options] = vi.mocked(goto).mock.calls[0];
      expect(new URL(address).searchParams.has("page")).toBe(false);
      expect(options).toEqual({ replaceState: true, noScroll: true, keepFocus: true });
    } finally {
      url.searchParams.delete("page");
    }
  });
});

describe("the usage of one user", () => {
  function openUser() {
    const { container } = render(UserPage);
    container.style.cssText = "display: flex; height: 100dvh; width: 100%;";
    return container;
  }
  /** The number of requests, which follows the number of days. */
  const requests = () =>
    page
      .getByText(m.usage_total_requests(), { exact: true })
      .element()
      .previousElementSibling?.textContent?.trim();

  it("belongs to the period, whichever answer comes last", async () => {
    openUser();
    await vi.waitFor(() => expect(requests()).toBe("30"));
    expect(shown("model")).toEqual(["model-30"]);
    const late = hold(api.getUserSummary, { user: user("The name before", 29) });
    const heading = page.getByRole("heading", { level: 1 });

    await beginLater();
    await vi.waitFor(() => expect(api.getUserSummary).toHaveBeenCalledTimes(2));
    await settled();
    await expect.element(page.getByText(m.usage_total_requests())).not.toBeInTheDocument();
    expect(shown("model")).toEqual([]);
    // Who the page is about does not depend on the period.
    await expect.element(heading).toHaveTextContent("Anna");

    await beginLater();
    await vi.waitFor(() => expect(requests()).toBe("28"));
    late();
    await settled();
    expect(requests()).toBe("28");
    expect(shown("model")).toEqual(["model-28"]);
    await expect.element(heading).toHaveTextContent("Anna");
  });

  it("can be asked for again, with models that add up to the total", async () => {
    const container = openUser();
    await vi.waitFor(() => expect(shown("model")).toEqual(["model-30"]));
    api.getUserSummary.mockRejectedValueOnce(backendError());

    await beginLater();

    await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_load_failed());
    expect(shown("model")).toEqual([]);
    expect(container.textContent).not.toContain("Raw text");
    await expectNoAxeViolations(container);
    // Used as much again meanwhile.
    api.getUserSummary.mockResolvedValueOnce(oneUser(29, 200));
    (retry.element() as HTMLElement).focus();
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(requests()).toBe("29"));
    expect(shown("model")).toEqual(["model-29"]);
    await expect.element(page.getByText(/^OpenAI:/)).toHaveTextContent("OpenAI: 200 (100.00%)");
    await expect.element(page.getByRole("row", { name: /model-29/ })).toHaveTextContent("200");
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
    await expect.element(page.getByRole("region", { name: m.usage() })).toHaveFocus();
  });

  it("says that there is no such user", async () => {
    api.getUserSummary.mockRejectedValue(
      new EneoError("User not found", "RESPONSE", 404, 9000, {}, { endpoint: "GET@/" })
    );
    openUser();
    await expect.element(page.getByText(m.usage_user_not_found(), { exact: true })).toBeVisible();
    await expect.element(retry).not.toBeInTheDocument();
  });

  it("can be asked for again when the answer that it is not there is not Eneo's own", async () => {
    // A proxy answers without a code while the server restarts.
    api.getUserSummary.mockRejectedValueOnce(
      new EneoError("", "RESPONSE", 404, 0, undefined, { endpoint: "GET@/" })
    );
    openUser();
    await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_load_failed());
    await expect.element(page.getByText(m.usage_user_not_found())).not.toBeInTheDocument();

    await retry.click();

    await vi.waitFor(() => expect(requests()).toBe("30"));
  });

  it("has the same level as in the list of users", async () => {
    api.getUserSummary.mockImplementation(async (_, range) => oneUser(days(range), nearTheLimit));
    openUser();
    await expect.element(level(m.usage_level_medium())).toBeVisible();

    await beginLater();

    await expect.element(level(m.usage_level_high())).toBeVisible();
  });
});
