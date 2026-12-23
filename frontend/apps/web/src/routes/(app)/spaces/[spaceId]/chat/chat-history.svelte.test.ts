import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import "../../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";
import { addressParams, restoreFrameUrl } from "$lib/test/shallowRouting";

const showError = vi.hoisted(() => vi.fn());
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
vi.mock("$lib/features/chat/components/conversation/ConversationView.svelte", () => ({
  default: () => {}
}));
vi.mock("$lib/features/chat/components/switcher/AssistantSwitcher.svelte", () => ({
  default: () => {}
}));
vi.mock("./insights/InsightsPage.svelte", () => ({ default: () => {} }));

import ChatPage from "./+page.svelte";

const conversation = (id: number) => ({
  id: `c${id}`,
  name: `Conversation ${id}`,
  created_at: "2026-12-22T09:00:00Z",
  messages: []
});
const list = vi.fn();
const remove = vi.fn();

/** Opens the history with the two newest of `total` conversations, and `open` in the chat. */
function openHistory({ open, total }: { open?: number; total: number }) {
  const opened = open ? `&session_id=c${open}` : "";
  route.url = new URL(
    `https://eneo.test/spaces/s1/chat/?type=assistant&id=a1&tab=history${opened}`
  );
  const { container } = render(ChatPage, {
    data: {
      eneo: { conversations: { list, delete: remove } },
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
        items: [conversation(total), conversation(total - 1)],
        total_count: total,
        next_cursor: total > 2 ? "next" : null
      }
    }
  } as never);
  container.style.cssText = "display: flex; height: 100dvh; width: 100%;";
  return container;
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
  remove.mockReset().mockResolvedValue(undefined);
  showError.mockClear();
});
afterEach(restoreFrameUrl);

it("loads one page for two quick presses, and keeps the keyboard's place", async () => {
  let answer!: (page: object) => void;
  list.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  const container = openHistory({ total: 5 });
  const more = page.getByRole("button", { name: m.load_more_conversations() });

  (more.element() as HTMLElement).focus();
  await userEvent.keyboard("{Enter}{Enter}");
  await expect.element(more).toHaveAttribute("aria-busy", "true");
  await expect.element(more).toHaveAttribute("aria-disabled", "true");
  await expect.element(more).toHaveFocus();
  await expectNoAxeViolations(container);

  answer({ items: [conversation(3), conversation(2)], total_count: 5, next_cursor: "last" });
  await expect.element(row(2)).toBeInTheDocument();
  await expect
    .element(count(m.loaded_conversations_count({ loaded: 4, total: 5 })))
    .toBeInTheDocument();
  await expect.element(more).toHaveFocus();
  expect(list).toHaveBeenCalledOnce();

  list.mockResolvedValueOnce({ items: [conversation(1)], total_count: 5, next_cursor: null });
  await userEvent.keyboard("{Enter}");
  await expect.element(count(m.loaded_all_conversations({ total: 5 }))).toHaveFocus();
  await expect.element(more).not.toBeInTheDocument();
  await expect.element(row(1)).toBeInTheDocument();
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

  await vi.waitFor(() => expect(showError).toHaveBeenCalledOnce());
  await expect.element(page.getByRole("alertdialog")).toBeVisible();
  await page.getByRole("button", { name: m.cancel(), exact: true }).click();
  await expect.element(row(2)).toBeVisible();
  await expect.element(count(m.loaded_all_conversations({ total: 2 }))).toBeInTheDocument();
  expect(addressParams().get("session_id")).toBe("c2");
});
