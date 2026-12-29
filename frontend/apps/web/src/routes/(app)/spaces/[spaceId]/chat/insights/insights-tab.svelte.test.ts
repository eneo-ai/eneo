import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import "../../../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

const api = vi.hoisted(() => ({
  statistics: vi.fn(),
  list: vi.fn(),
  get: vi.fn(),
  ask: vi.fn(),
  getJobStatus: vi.fn()
}));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({
    analytics: {
      insights: {
        statistics: api.statistics,
        conversations: { list: api.list, get: api.get },
        ask: api.ask,
        getJobStatus: api.getJobStatus
      }
    }
  })
}));
const klarsprak = { type: "assistant", id: "a1", name: "Klarspråk" };
const avtal = { type: "assistant", id: "a2", name: "Avtal" };
const chat = $state({ partner: klarsprak });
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

const question = page.getByRole("textbox", { name: m.ask_a_question() });
/** Sends the question at once, whatever is waited for. */
const send = () => question.element().closest("form")!.requestSubmit();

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
  api.get.mockReset();
  api.ask.mockReset().mockResolvedValue({ answer: "Mest om bygglov.", status: "completed" });
  api.getJobStatus.mockReset();
  chat.partner = klarsprak;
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

it("counts again when an earlier period is chosen again, as the list of conversations does", async () => {
  render(InsightsPage);
  await vi.waitFor(() => expect(figures()).toEqual(["30", "60"]));
  await beginLater();
  await vi.waitFor(() => expect(figures()).toEqual(["29", "58"]));

  // Someone has started a conversation meanwhile.
  api.statistics.mockResolvedValueOnce(statistics(31));
  await userEvent.keyboard("{ArrowDown}");

  await vi.waitFor(() => expect(figures()).toEqual(["31", "62"]));
  expect(api.statistics).toHaveBeenCalledTimes(3);
  expect(api.list).toHaveBeenCalledTimes(3);
});

it("asks about the dates in the date picker, also right after one was changed", async () => {
  render(InsightsPage);
  await vi.waitFor(() => expect(figures()).toEqual(["30", "60"]));
  await question.fill("Vad handlar frågorna om?");

  await beginLater();
  send();

  await expect.element(page.getByText("Mest om bygglov.")).toBeVisible();
  const period = { startDate: "2026-11-25", endDate: "2026-12-24" };
  expect(api.ask).toHaveBeenCalledExactlyOnceWith(expect.objectContaining(period));
  await vi.waitFor(() => expect(figures()).toEqual(["29", "58"]));
  await new Promise((resolve) => setTimeout(resolve, 400));
  expect(api.statistics).toHaveBeenCalledTimes(2);
  expect(api.statistics).toHaveBeenLastCalledWith(expect.objectContaining(period));
});

it("asks about the period of the figures while a date is not complete", async () => {
  render(InsightsPage);
  await vi.waitFor(() => expect(figures()).toEqual(["30", "60"]));
  await question.fill("Vad handlar frågorna om?");
  document.querySelector<HTMLElement>('[role="spinbutton"][data-segment="day"]')!.focus();
  // The page's clock is the test's, so that a slow machine is not a person who chooses 2 November.
  vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"], now: Date.now() });
  await userEvent.keyboard("{Backspace}{Backspace}");
  vi.advanceTimersByTime(1000);

  send();

  await expect.element(page.getByText("Mest om bygglov.")).toBeVisible();
  expect(api.ask).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ startDate: "2026-11-24", endDate: "2026-12-24" })
  );
  expect(figures()).toEqual(["30", "60"]);
});

it("takes an answer away with its dates, and leaves its question to be asked again", async () => {
  const answer = page.getByText("Mest om bygglov.");
  render(InsightsPage);
  await question.fill("Vad handlar frågorna om?");
  send();
  await expect.element(answer).toBeVisible();
  await expect.element(question).toHaveValue("");

  await beginLater();
  await expect.element(answer).not.toBeInTheDocument();
  await expect.element(question).toHaveValue("Vad handlar frågorna om?");

  send();
  await expect.element(answer).toBeVisible();
  await question.fill("Vilka frågor gäller bygglov?");
  await beginLater();
  await expect.element(answer).not.toBeInTheDocument();
  await expect.element(question).toHaveValue("Vilka frågor gäller bygglov?");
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

it.each([
  ["has been read", true],
  ["is still on its way", false]
])("does not show a conversation from the period before that %s", async (_, read) => {
  const list = (name: string) => ({ items: [conversation(name)], total_count: 1 });
  api.list.mockResolvedValueOnce(list("one")).mockResolvedValueOnce(list("two"));
  const opened = (name: string) => ({ ...conversation(name), messages: [] });
  let answer!: () => void;
  api.get.mockReturnValueOnce(new Promise((resolve) => (answer = () => resolve(opened("one")))));
  const dialog = page.getByRole("dialog");
  const row = (name: string) => dialog.getByRole("button", { name, exact: true });
  const preview = dialog.getByText(m.insights_conversation_no_messages());
  render(InsightsPage);
  await openConversations();
  await row("one").click();
  await vi.waitFor(() => expect(api.get).toHaveBeenCalledOnce());
  if (read) {
    answer();
    await expect.element(preview).toBeVisible();
  }
  await userEvent.keyboard("{Escape}");
  await expect.element(dialog).not.toBeInTheDocument();

  await beginLater();
  await vi.waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
  await openConversations();
  await expect.element(row("two")).toBeVisible();
  await expect.element(dialog.getByText(m.insights_select_conversation())).toBeVisible();
  if (!read) {
    answer();
    await settled();
    await expect.element(dialog.getByText(m.insights_select_conversation())).toBeVisible();
  }
  expect(preview.query()).toBeNull();

  api.get.mockResolvedValueOnce(opened("two"));
  await row("two").click();
  await expect.element(preview).toBeVisible();
});

describe("a conversation that is on its way", () => {
  const dialog = page.getByRole("dialog");
  const row = (name: string) => dialog.getByRole("button", { name, exact: true });
  const loading = dialog.getByText(m.loading_ellipsis());
  const none = dialog.getByText(m.insights_select_conversation());
  /** The conversations that are asked for, to be answered one by one. */
  let asked: { arrives: () => void; fails: () => void }[];

  beforeEach(async () => {
    asked = [];
    api.list.mockImplementation(async ({ nameFilter }: { nameFilter?: string }) => ({
      items: nameFilter ? [conversation("two")] : [conversation("one"), conversation("two")],
      next_cursor: null,
      total_count: nameFilter ? 1 : 2
    }));
    api.get.mockImplementation(
      ({ id }: { id: string }) =>
        new Promise((resolve, reject) => {
          asked.push({
            arrives: () => resolve({ ...conversation(id), messages: [] }),
            fails: () => reject(new Error("offline"))
          });
        })
    );
    render(InsightsPage);
    await openConversations();
    await row("one").click();
    await expect.element(loading).toBeVisible();
  });

  it.each(["arrives", "fails"] as const)(
    "cannot be selected again during a search, also when its preview %s later",
    async (outcome) => {
      let finishSearch!: () => void;
      api.list.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishSearch = () =>
              resolve({ items: [conversation("two")], next_cursor: null, total_count: 1 });
          })
      );
      await dialog.getByRole("textbox").fill("two");
      await vi.waitFor(() => expect(finishSearch).toBeDefined());
      await expect.element(row("one")).not.toBeInTheDocument();
      await expect.element(row("two")).not.toBeInTheDocument();
      await expect.element(none).toBeVisible();

      finishSearch();
      await expect.element(row("two")).toBeVisible();
      expect(row("one").query()).toBeNull();
      asked[0][outcome]();
      await settled();
      await expect.element(none).toBeVisible();
      expect(dialog.getByRole("alert").query()).toBeNull();
    }
  );

  it.each(["arrives", "fails"] as const)(
    "is still waited for when the one that was chosen before it %s",
    async (outcome) => {
      await row("two").click();
      await vi.waitFor(() => expect(asked).toHaveLength(2));

      asked[0][outcome]();
      await settled();
      await expect.element(loading).toBeVisible();

      asked[1].arrives();
      await expect.element(dialog.getByText(m.insights_conversation_no_messages())).toBeVisible();
    }
  );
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

it("does not say that nothing matches a search that could not be made", async () => {
  api.list.mockResolvedValue({ items: [conversation("one")], next_cursor: null, total_count: 1 });
  render(InsightsPage);
  await openConversations();
  const dialog = page.getByRole("dialog");
  await expect.element(dialog.getByText("one", { exact: true })).toBeVisible();

  api.list.mockImplementationOnce(refuse);
  await dialog.getByRole("textbox").fill("bygglov");
  await expect
    .element(dialog.getByRole("alert"))
    .toHaveTextContent(m.insights_conversations_load_failed());
  const nothing = m.ui_no_items_matching({ resourceNamePlural: m.resource_questions() });
  expect(dialog.getByText(nothing).query()).toBeNull();

  api.list.mockResolvedValueOnce({ items: [], next_cursor: null, total_count: 0 });
  await dialog.getByRole("button", { name: m.retry() }).click();
  await expect.element(dialog.getByText(nothing)).toBeVisible();
  expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ nameFilter: "bygglov" }));
});

it("does not blame a new search for what the one before could not load", async () => {
  api.list.mockResolvedValue({ items: [conversation("one")], next_cursor: "next", total_count: 2 });
  render(InsightsPage);
  await openConversations();
  const dialog = page.getByRole("dialog");
  api.list.mockImplementationOnce(refuse);
  await dialog.getByRole("button", { name: m.load_more_conversations() }).click();
  await expect.element(dialog.getByRole("alert")).toBeVisible();

  let answer!: (conversations: object) => void;
  api.list.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  await dialog.getByRole("textbox").fill("bygglov");
  await expect.element(dialog.getByText(m.loading_ellipsis())).toBeVisible();
  expect(dialog.getByRole("alert").query()).toBeNull();

  answer({ items: [conversation("two")], next_cursor: null, total_count: 1 });
  await expect.element(dialog.getByText("two", { exact: true })).toBeVisible();
});

type Listed = { startDate: string; nextCursor?: string; nameFilter?: string };
const twoPages = { items: [conversation("one")], next_cursor: "next", total_count: 2 };
const lastPage = { items: [conversation("two")], next_cursor: null, total_count: 2 };

it("ends a search when the list is closed", async () => {
  api.list.mockImplementation(async ({ nextCursor }: Listed) => (nextCursor ? lastPage : twoPages));
  render(InsightsPage);
  await openConversations();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("textbox").fill("bygglov");
  const search = expect.objectContaining({ nameFilter: "bygglov" });
  await vi.waitFor(() => expect(api.list).toHaveBeenLastCalledWith(search));
  await userEvent.keyboard("{Escape}");
  await expect.element(dialog).not.toBeInTheDocument();

  await openConversations();
  await dialog.getByRole("button", { name: m.load_more_conversations() }).click();
  await expect.element(dialog.getByText("two", { exact: true })).toBeVisible();
  // The whole list came a moment later, in place of what had been loaded by then.
  await new Promise((resolve) => setTimeout(resolve, 400));
  await expect.element(dialog.getByText("two", { exact: true })).toBeVisible();
  expect(api.list).toHaveBeenCalledTimes(4);
});

describe("a request for the period before that is never answered", () => {
  const dialog = page.getByRole("dialog");
  const more = dialog.getByRole("button", { name: m.load_more_conversations() });
  const retry = dialog.getByRole("button", { name: m.retry() });

  /** Closes the list while the request is on its way, and opens it again for another period. */
  async function changePeriod(calls: number) {
    await vi.waitFor(() => expect(api.list).toHaveBeenCalledTimes(calls));
    await userEvent.keyboard("{Escape}");
    await expect.element(dialog).not.toBeInTheDocument();
    await beginLater();
    await vi.waitFor(() => expect(api.list).toHaveBeenCalledTimes(calls + 1));
    await openConversations();
  }

  it("does not stop the person from trying again", async () => {
    api.list
      .mockImplementationOnce(refuse)
      .mockReturnValueOnce(new Promise(() => {}))
      .mockImplementationOnce(refuse)
      .mockResolvedValueOnce({ items: [conversation("two")], next_cursor: null, total_count: 1 });
    render(InsightsPage);
    await openConversations();
    await retry.click();

    await changePeriod(2);
    await retry.click();
    await expect.element(dialog.getByText("two", { exact: true })).toBeVisible();
  });

  it.each([
    ["the next page", () => more.click()],
    ["a search", () => dialog.getByRole("textbox").fill("bygglov")]
  ])("does not stop the person from loading more: %s", async (_, ask) => {
    api.list.mockImplementation(async ({ startDate, nextCursor, nameFilter }: Listed) => {
      if (startDate === "2026-11-24" && (nextCursor || nameFilter)) await new Promise(() => {});
      return nextCursor ? lastPage : twoPages;
    });
    render(InsightsPage);
    await openConversations();
    await expect.element(more).toBeEnabled();
    await ask();

    await changePeriod(2);
    await more.click({ timeout: 2000 });
    await expect.element(dialog.getByText("two", { exact: true })).toBeVisible();
  });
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

describe.each([
  ["another assistant is open", () => void (chat.partner = avtal), { chatPartner: avtal }],
  ["other dates have been chosen", () => beginLater(), { startDate: "2026-11-25" }]
])("an analysis that ends when %s", (_, change, chosen) => {
  type End = { resolve: (answer: unknown) => void; reject: (error: Error) => void };

  /** Held back until the test lets it end. */
  function holdBack(request: Mock) {
    let end!: End;
    request.mockReturnValueOnce(
      new Promise((resolve, reject) => {
        end = { resolve, reject };
      })
    );
    return end;
  }

  it.each([
    ["at once", "ask", "Mest om bygglov."],
    ["at once", "ask", undefined],
    ["as a job", "getJobStatus", "Mest om bygglov."],
    ["as a job", "getJobStatus", undefined]
  ] as const)("is left out: %s, %s, %s", async (_, request, answer) => {
    if (request === "getJobStatus") {
      api.ask.mockResolvedValueOnce({ isAsync: true, jobId: "job-1", status: "queued" });
    }
    const late = holdBack(api[request]);
    render(InsightsPage);
    await question.fill("Vad handlar frågorna om?");
    send();
    await vi.waitFor(() => expect(api[request]).toHaveBeenCalledOnce());

    await change();
    await vi.waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
    if (answer) late.resolve({ status: "completed", answer });
    else late.reject(new Error("offline"));
    await settled();

    await expect.element(page.getByText("Mest om bygglov.")).not.toBeInTheDocument();
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
    await expect.element(page.getByRole("region")).not.toBeInTheDocument();
  });

  it("does not hold up the next question", async () => {
    const late = holdBack(api.ask);
    render(InsightsPage);
    await question.fill("Vad handlar frågorna om?");
    send();
    await vi.waitFor(() => expect(api.ask).toHaveBeenCalledOnce());

    await change();
    await expect.element(page.getByRole("region")).not.toBeInTheDocument();
    api.ask.mockResolvedValueOnce({ answer: "Mest om hyra.", status: "completed" });
    await question.fill("Vilka avtal gäller det?");
    send();
    await expect.element(page.getByText("Mest om hyra.")).toBeVisible();
    expect(api.ask).toHaveBeenLastCalledWith(expect.objectContaining(chosen));

    late.resolve({ answer: "Mest om bygglov.", status: "completed" });
    await settled();
    await expect.element(page.getByText("Mest om hyra.")).toBeVisible();
    await expect.element(page.getByText("Mest om bygglov.")).not.toBeInTheDocument();
  });
});
