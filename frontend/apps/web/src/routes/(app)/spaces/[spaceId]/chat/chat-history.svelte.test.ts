import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import "../../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";
import { addressParams, replaceShallowState, restoreFrameUrl } from "$lib/test/shallowRouting";

const showError = vi.hoisted(() => vi.fn());
vi.mock("$lib/core/constants", async (importOriginal) => ({
  ...(await importOriginal<typeof import("$lib/core/constants")>()),
  PAGINATION: { PAGE_SIZE: 2 }
}));
vi.mock("$lib/core/errors", async (importOriginal) => ({
  ...(await importOriginal<typeof import("$lib/core/errors")>()),
  toastError: showError
}));
const route = vi.hoisted(() => ({ url: new URL("https://eneo.test/"), state: {} as object }));
vi.mock("$app/state", () => ({ page: route }));
vi.mock("$app/navigation", async () => {
  const { replaceShallowState } = await import("$lib/test/shallowRouting");
  const shallow = (url: URL | string, state: unknown) => replaceShallowState(route, url, state);
  return {
    goto: vi.fn(),
    afterNavigate: vi.fn(),
    beforeNavigate: vi.fn(),
    pushState: shallow,
    replaceState: shallow
  };
});
vi.mock("$lib/core/AppContext.js", async () => {
  const { readable } = await import("svelte/store");
  const userInfo = readable({ firstName: "Kim" });
  return {
    getAppContext: () => ({ user: { hasPermission: () => false }, state: { userInfo } })
  };
});
vi.mock("$lib/features/spaces/SpacesManager", async () => {
  const { readable } = await import("svelte/store");
  return { getSpacesManager: () => ({ state: { currentSpace: readable({ routeId: "s1" }) } }) };
});
vi.mock("$lib/features/attachments/AttachmentUrlService.svelte", () => ({
  getAttachmentUrlService: () => ({})
}));
vi.mock("$lib/features/file-preview/FilePreview.svelte", () => ({ initFilePreview: () => {} }));
const opened = vi.hoisted(() => ({ chat: undefined as unknown as ChatService }));
vi.mock("$lib/features/chat/components/conversation/ConversationView.svelte", async () => {
  const { getChatService } = await import("$lib/features/chat/ChatService.svelte");
  return { default: () => void (opened.chat = getChatService()) };
});
vi.mock("$lib/features/chat/components/switcher/AssistantSwitcher.svelte", () => ({
  default: () => {}
}));
vi.mock("./insights/InsightsPage.svelte", () => ({ default: () => {} }));

import type { ChatService } from "$lib/features/chat/ChatService.svelte";
import ChatPage from "./+page.svelte";

const conversation = (id: number) => ({
  id: `c${id}`,
  name: `Conversation ${id}`,
  created_at: `2026-12-22T09:0${id}:00Z`,
  messages: []
});
const list = vi.fn();
const get = vi.fn();
const remove = vi.fn();

type Opened = { open?: number; total: number; test?: boolean; tab?: string };
/** Opens the history with the two newest of `total` conversations, and `open` in the chat. */
function openHistory({ open, total, test, tab = "history" }: Opened) {
  const opened = (open ? `&session_id=c${open}` : "") + (test ? "&test_specialists=1" : "");
  route.url = new URL(`https://eneo.test/spaces/s1/chat/?type=assistant&id=a1&tab=${tab}${opened}`);
  replaceShallowState(route, route.url, {});
  const view = render(ChatPage, {
    data: {
      eneo: { conversations: { list, get, delete: remove } },
      currentSpace: { name: "Kansliet", personal: false },
      chatPartner: {
        id: "a1",
        type: "assistant",
        name: "Avgifter",
        permissions: [],
        tools: { assistants: [] }
      },
      initialConversation: open ? conversation(open) : null,
      missingConversation: false,
      initialHistory: {
        items: [conversation(total), conversation(total - 1)].slice(0, total),
        total_count: total,
        next_cursor: total > 2 ? "next" : null
      }
    }
  } as never);
  view.container.style.cssText = "display: flex; height: 100dvh; width: 100%;";
  return view;
}

const row = (id: number) => page.getByRole("button", { name: `Conversation ${id}`, exact: true });
const count = (text: string) => page.getByRole("status").filter({ hasText: text });

async function deleteFirst() {
  await page.getByRole("button", { name: m.delete_conversation() }).first().click();
  await page.getByRole("button", { name: m.delete(), exact: true }).click();
}

beforeEach(() => {
  route.state = {};
  list.mockReset();
  get.mockReset();
  remove.mockReset().mockResolvedValue(undefined);
  showError.mockClear();
});
afterEach(restoreFrameUrl);

it("opens a conversation, and names it in the address", async () => {
  get.mockResolvedValueOnce(conversation(1));
  openHistory({ total: 2 });
  await row(1).click();
  await expect.poll(() => addressParams().get("session_id")).toBe("c1");
  expect(route.state).toEqual({ conversation: conversation(1), tab: "chat" });
});

it.each(["arrives", "fails"])(
  "leaves the next page alone when a conversation %s that was chosen before it",
  async (outcome) => {
    let answer!: () => void;
    const settled = new Promise((resolve, reject) => {
      answer = () =>
        outcome === "fails" ? reject(new Error("offline")) : resolve(conversation(1));
    });
    get.mockReturnValueOnce(settled);
    const { unmount } = openHistory({ total: 2 });
    await row(1).click();
    await vi.waitFor(() => expect(get).toHaveBeenCalledOnce());

    unmount();
    const nextPage = {};
    replaceShallowState(route, "https://eneo.test/spaces/s1/assistants?sort=name", nextPage);
    answer();
    await settled.catch(() => {});
    await new Promise((resolve) => setTimeout(resolve));

    expect(addressParams().get("sort")).toBe("name");
    expect(addressParams().get("session_id")).toBeNull();
    expect(route.state).toBe(nextPage);
    expect(showError).not.toHaveBeenCalled();
  }
);

it("does not say on the next page that more conversations could not be loaded", async () => {
  let fail!: (error: Error) => void;
  const asked = new Promise((_, reject) => (fail = reject));
  list.mockReturnValueOnce(asked);
  const { unmount } = openHistory({ total: 3 });
  await page.getByRole("button", { name: m.load_more_conversations() }).click();
  await vi.waitFor(() => expect(list).toHaveBeenCalledOnce());

  unmount();
  fail(new Error("offline"));
  await asked.catch(() => {});
  await new Promise((resolve) => setTimeout(resolve));

  expect(showError).not.toHaveBeenCalled();
});

it("loads one page for two quick presses, and keeps the keyboard's place", async () => {
  let answer!: (page: object) => void;
  list.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  const { container } = openHistory({ total: 5 });
  const more = page.getByRole("button", { name: m.load_more_conversations() });

  (more.element() as HTMLElement).focus();
  await userEvent.keyboard("{Enter}{Enter}");
  await expect.element(more).toHaveAttribute("aria-busy", "true");
  await expect.element(more).toHaveAttribute("aria-disabled", "true");
  await expect.element(more).toHaveFocus();
  await expectNoAxeViolations(container);

  // Another tab has started a conversation since we opened the history.
  answer({ items: [conversation(3), conversation(2)], total_count: 6, next_cursor: "last" });
  await expect.element(row(2)).toBeInTheDocument();
  await expect
    .element(count(m.loaded_conversations_count({ loaded: 4, total: 6 })))
    .toBeInTheDocument();
  await expect.element(more).toHaveFocus();
  expect(list).toHaveBeenCalledOnce();

  // The button goes with the last page, and the keyboard goes on at what came.
  list.mockResolvedValueOnce({
    items: [6, 5, 4, 3, 2, 1].map(conversation),
    total_count: 6,
    next_cursor: null
  });
  await userEvent.keyboard("{Enter}");
  await expect.element(row(6)).toHaveFocus();
  await expect.element(row(1)).toBeInTheDocument();
  await expect.element(more).not.toBeInTheDocument();
  await expect.element(count(m.loaded_all_conversations({ total: 6 }))).toBeInTheDocument();
});

it("goes on at the conversation that came, also when the oldest are shown first", async () => {
  openHistory({ total: 3 });
  await page.getByRole("button", { name: m.created() }).click();
  await expect.element(page.getByRole("row").nth(1)).toHaveTextContent("Conversation 2");
  list.mockResolvedValueOnce({
    items: [3, 2, 1].map(conversation),
    total_count: 3,
    next_cursor: null
  });
  await page.getByRole("button", { name: m.load_more_conversations() }).click();

  await expect.element(page.getByRole("row").nth(1)).toHaveTextContent("Conversation 1");
  await expect.element(row(1)).toHaveFocus();
});

it.each([
  ["the next one", 3, 1, 2],
  ["the one before the last", 2, 2, 2]
])("goes on at %s after a deletion", async (_, total, nth, goesOnAt) => {
  openHistory({ total });
  const button = page.getByRole("button", { name: m.delete_conversation() }).nth(nth - 1);
  (button.element() as HTMLElement).focus();
  await userEvent.keyboard("{Enter}");
  await expect.element(page.getByRole("alertdialog")).toBeVisible();
  await page.getByRole("button", { name: m.delete(), exact: true }).click();

  await expect.element(page.getByRole("alertdialog")).not.toBeInTheDocument();
  await expect.element(row(goesOnAt)).toHaveFocus();
});

it("goes on at the heading once every conversation is deleted", async () => {
  openHistory({ total: 1 });
  await deleteFirst();
  await expect.element(page.getByRole("heading", { name: m.history() })).toHaveFocus();
});

it("goes on at the count when the filter hides what came", async () => {
  openHistory({ total: 3 });
  await page.getByRole("textbox").fill("Conversation 3");
  await expect.element(row(2)).not.toBeInTheDocument();
  list.mockResolvedValueOnce({
    items: [3, 2, 1].map(conversation),
    total_count: 3,
    next_cursor: null
  });
  await page.getByRole("button", { name: m.load_more_conversations() }).click();
  await expect.element(count(m.loaded_all_conversations({ total: 3 }))).toHaveFocus();
});

it("deletes the conversation that was chosen, also when the list has changed since", async () => {
  remove.mockRejectedValueOnce(new Error("offline"));
  openHistory({ total: 2 });
  await deleteFirst();
  const dialog = page.getByRole("alertdialog");
  await expect.element(dialog.getByRole("alert")).toBeVisible();

  list.mockResolvedValueOnce({
    items: [conversation(9), conversation(2), conversation(1)],
    total_count: 3,
    next_cursor: null
  });
  await opened.chat.reloadHistory();
  await expect.element(dialog).toHaveTextContent("Conversation 2");
  await dialog.getByRole("button", { name: m.delete(), exact: true }).click();

  await expect.element(dialog).not.toBeInTheDocument();
  expect(remove.mock.calls.map(([{ id }]) => id)).toEqual(["c2", "c2"]);
});

it("says that a deletion failed, also when the list no longer has the conversation", async () => {
  let fail!: (error: Error) => void;
  remove.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)));
  openHistory({ total: 2 });
  await deleteFirst();
  list.mockResolvedValueOnce({ items: [conversation(1)], total_count: 1, next_cursor: null });
  await opened.chat.reloadHistory();
  await expect.element(page.getByRole("alertdialog")).not.toBeInTheDocument();

  const error = new Error("offline");
  fail(error);

  await expect
    .poll(() => showError)
    .toHaveBeenCalledExactlyOnceWith(error, m.delete_conversation());
});

it("names no conversation in the address once the open one is deleted", async () => {
  openHistory({ open: 2, total: 2 });
  expect(addressParams().get("session_id")).toBe("c2");

  await deleteFirst();

  await expect.element(row(2)).not.toBeInTheDocument();
  await expect.element(count(m.loaded_all_conversations({ total: 1 }))).toBeInTheDocument();
  await expect
    .element(page.getByRole("button", { name: m.load_more_conversations() }))
    .not.toBeInTheDocument();
  expect(addressParams().get("session_id")).toBeNull();
});

it("does not leave a test of drafts to the chat that follows it", async () => {
  openHistory({ total: 2, test: true });
  opened.chat.currentConversation = { ...conversation(2), test_draft_specialists: true };
  await expect.poll(() => addressParams().get("session_id")).toBe("c2");

  await deleteFirst();

  // Loaded again, the page opens a test when the address says so and names no conversation.
  await expect.poll(() => addressParams().get("session_id")).toBeNull();
  expect(addressParams().get("test_specialists")).toBeNull();
});

it("names the tab that is shown when the assistant has no insights to show", async () => {
  openHistory({ total: 2, tab: "insights" });
  await expect
    .element(page.getByRole("tab", { name: m.chat() }))
    .toHaveAttribute("aria-selected", "true");
  opened.chat.currentConversation = conversation(2);
  await expect.poll(() => addressParams().get("session_id")).toBe("c2");
  expect(addressParams().get("tab")).toBe("chat");
});

it("keeps naming the open conversation when another one is deleted", async () => {
  openHistory({ open: 1, total: 2 });

  await deleteFirst();

  await expect.element(row(2)).not.toBeInTheDocument();
  expect(addressParams().get("session_id")).toBe("c1");
});

it("leaves everything as it was when a conversation could not be deleted", async () => {
  remove.mockRejectedValue(new Error("offline"));
  openHistory({ open: 2, total: 2 });

  await deleteFirst();

  // Why is said in the dialog, which stays open
  await expect.element(page.getByRole("alertdialog").getByRole("alert")).toBeVisible();
  expect(showError).not.toHaveBeenCalled();
  await page.getByRole("button", { name: m.cancel(), exact: true }).click();
  await expect.element(row(2)).toBeVisible();
  await expect.element(count(m.loaded_all_conversations({ total: 2 }))).toBeInTheDocument();
  expect(addressParams().get("session_id")).toBe("c2");
});
