import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";

const route = vi.hoisted(() => ({ url: new URL("https://eneo.test/dashboard/a1"), state: {} }));
vi.mock("$app/state", () => ({ page: route }));
const pushState = vi.hoisted(() => vi.fn());
vi.mock("$app/navigation", () => ({ pushState, replaceState: vi.fn() }));
const showError = vi.hoisted(() => vi.fn());
vi.mock("$lib/core/errors", async (importOriginal) => ({
  ...(await importOriginal<typeof import("$lib/core/errors")>()),
  toastError: showError
}));
vi.mock("$lib/features/chat/components/conversation/ConversationView.svelte", () => ({
  default: () => {}
}));

import DashboardChat from "./+page.svelte";

const conversation = {
  id: "c1",
  name: "Avgifter",
  created_at: "2026-12-22T09:00:00Z",
  messages: []
};

/** Chooses the conversation in the history, which `answer` then answers. */
async function choose(answer: Promise<typeof conversation>) {
  const get = vi.fn().mockReturnValueOnce(answer);
  const view = render(DashboardChat, {
    data: {
      eneo: { conversations: { get } },
      chatPartner: { id: "a1", type: "assistant", name: "Klarspråk", tools: { assistants: [] } },
      initialConversation: null,
      initialHistory: { items: [conversation], total_count: 1, next_cursor: null }
    }
  } as never);
  await page.getByRole("button", { name: m.history() }).click();
  await page.getByRole("button", { name: conversation.name }).click();
  await vi.waitFor(() => expect(get).toHaveBeenCalledOnce());
  return view;
}

it("opens a conversation, and names it in the address", async () => {
  pushState.mockClear();
  await choose(Promise.resolve(conversation));
  await expect
    .poll(() => pushState.mock.calls)
    .toEqual([["/dashboard/a1/c1", { conversation, tab: "chat" }]]);
});

it.each(["arrives", "fails"])(
  "leaves the next page alone when a conversation %s that was chosen before it",
  async (outcome) => {
    pushState.mockClear();
    let answer!: () => void;
    const answered = new Promise<typeof conversation>((resolve, reject) => {
      answer = () => (outcome === "fails" ? reject(new Error("offline")) : resolve(conversation));
    });
    const { unmount } = await choose(answered);

    unmount();
    answer();
    await answered.catch(() => {});
    await new Promise((resolve) => setTimeout(resolve));

    expect(pushState).not.toHaveBeenCalled();
    expect(showError).not.toHaveBeenCalled();
  }
);
