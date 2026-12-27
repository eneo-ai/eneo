import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import "../../../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

const api = vi.hoisted(() => ({ statistics: vi.fn(), list: vi.fn() }));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({
    analytics: { insights: { statistics: api.statistics, conversations: { list: api.list } } }
  })
}));
const settings = { default_timezone: "Europe/Stockholm" };
vi.mock("$lib/core/AppContext", () => ({ getAppContext: () => ({ settings }) }));
const chat = $state({ partner: { type: "assistant", id: "a1", name: "Klarspråk" } });
vi.mock("$lib/features/chat/ChatService.svelte", () => ({ getChatService: () => chat }));

import InsightsPage from "./InsightsPage.svelte";

type Range = { startDate: string; endDate: string };
/** The figures for a period are its number of days, so that one is told from another. */
const days = ({ startDate, endDate }: Range) =>
  (Date.parse(endDate) - Date.parse(startDate)) / (24 * 60 * 60 * 1000);
const statistics = (count: number) => ({ total_conversations: count, total_questions: count * 2 });

/** Fails later than the page has been drawn, as a request does. */
async function refuse(): Promise<never> {
  await new Promise((resolve) => setTimeout(resolve, 10));
  throw new Error("offline");
}

const figures = () =>
  [...document.querySelectorAll(".text-2xl")].map((figure) => figure.textContent?.trim());
const settled = () => new Promise((resolve) => setTimeout(resolve, 200));

/** The period begins on 24 November. Each press begins it a day later. */
async function beginLater(presses = 1) {
  document.querySelector<HTMLElement>('[role="spinbutton"][data-segment="day"]')!.focus();
  await userEvent.keyboard("{ArrowUp}".repeat(presses));
}

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-23T12:00:00Z") });
  await page.viewport(1400, 900);
  api.statistics.mockReset().mockImplementation(async (range: Range) => statistics(days(range)));
  api.list.mockReset().mockResolvedValue({ items: [], next_cursor: null, total_count: 0 });
});

afterEach(() => void vi.useRealTimers());

it("does not show the figures for the period before while the new ones are loaded", async () => {
  render(InsightsPage);
  await vi.waitFor(() => expect(figures()).toEqual(["30", "60"]));
  let answer!: () => void;
  api.statistics.mockReturnValueOnce(
    new Promise((resolve) => (answer = () => resolve(statistics(29))))
  );

  await beginLater();
  await vi.waitFor(() => expect(api.statistics).toHaveBeenCalledTimes(2));
  await settled();
  expect(figures()).toEqual([]);

  answer();
  await vi.waitFor(() => expect(figures()).toEqual(["29", "58"]));
});

it("asks once for figures that cannot be loaded, and again when the person wants to", async () => {
  const { container } = render(InsightsPage);
  await vi.waitFor(() => expect(figures()).toEqual(["30", "60"]));
  api.statistics.mockImplementation(refuse);

  await beginLater();
  await expect.element(page.getByRole("alert")).toHaveTextContent(m.insights_load_failed());
  await settled();
  expect(api.statistics).toHaveBeenCalledTimes(2);
  expect(figures()).toEqual([]);
  await expectNoAxeViolations(container);

  api.statistics.mockResolvedValueOnce(statistics(29));
  await page.getByRole("button", { name: m.retry() }).click();
  await vi.waitFor(() => expect(figures()).toEqual(["29", "58"]));
  await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
});

it("asks once for conversations that cannot be loaded", async () => {
  render(InsightsPage);
  await vi.waitFor(() => expect(figures()).toEqual(["30", "60"]));
  api.list.mockImplementation(refuse);

  await beginLater();
  await vi.waitFor(() => expect(figures()).toEqual(["29", "58"]));
  await settled();

  expect(api.list).toHaveBeenCalledTimes(2);
});

const conversation = (name: string) => ({ id: name, name, created_at: "2026-12-22T09:00:00Z" });
const openConversations = () =>
  page.getByRole("button", { name: m.explore_conversations() }).click();

it("does not show conversations from the period before while the new ones are loaded", async () => {
  api.list.mockResolvedValue({ items: [conversation("one")], next_cursor: "next", total_count: 2 });
  render(InsightsPage);
  await vi.waitFor(() => expect(api.list).toHaveBeenCalledOnce());
  await settled();
  let answer!: () => void;
  const later = { items: [conversation("two")], next_cursor: null, total_count: 1 };
  api.list.mockReturnValueOnce(new Promise((resolve) => (answer = () => resolve(later))));

  await beginLater();
  await vi.waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
  await openConversations();

  const dialog = page.getByRole("dialog");
  await expect.element(dialog.getByText(m.loading(), { exact: true })).toBeVisible();
  expect(dialog.getByText("one", { exact: true }).query()).toBeNull();
  expect(dialog.getByText(m.no_questions_found_timeframe()).query()).toBeNull();
  // It would have gone on from where the period before ended.
  expect(dialog.getByRole("button", { name: m.load_more_conversations() }).query()).toBeNull();

  answer();
  await expect.element(dialog.getByText("two", { exact: true })).toBeVisible();
});

it("does not say that there are no conversations when they could not be loaded", async () => {
  api.list.mockImplementationOnce(refuse);
  render(InsightsPage);
  await openConversations();

  const dialog = page.getByRole("dialog");
  await expect
    .element(dialog.getByRole("alert"))
    .toHaveTextContent(m.insights_conversations_load_failed());
  expect(dialog.getByText(m.no_questions_found_timeframe()).query()).toBeNull();

  await dialog.getByRole("button", { name: m.retry() }).click();
  await expect.element(dialog.getByText(m.no_questions_found_timeframe())).toBeVisible();
  await expect.element(dialog.getByRole("alert")).not.toBeInTheDocument();
});

it("loads the rest of the conversations when that is refused at first", async () => {
  api.list.mockResolvedValue({ items: [conversation("one")], next_cursor: "next", total_count: 2 });
  render(InsightsPage);
  await openConversations();
  await expect.element(page.getByText("one", { exact: true })).toBeVisible();

  api.list.mockImplementationOnce(refuse);
  await page.getByRole("button", { name: m.load_more_conversations() }).click();
  await expect
    .element(page.getByRole("alert"))
    .toHaveTextContent(m.insights_conversations_load_failed());
  await expect.element(page.getByText("one", { exact: true })).toBeVisible();

  api.list.mockResolvedValueOnce({ items: [conversation("two")], total_count: 2 });
  await page.getByRole("button", { name: m.retry() }).click();
  await expect.element(page.getByText("two", { exact: true })).toBeVisible();
  await expect.element(page.getByText("one", { exact: true })).toBeVisible();
  expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ nextCursor: "next" }));
  await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
});
