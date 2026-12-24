import { expect, it, onTestFinished, vi } from "vitest";

const page = vi.hoisted(() => ({
  url: new URL("https://eneo.test/spaces/s1/chat/?session_id=c1&tab=history&type=assistant&id=a1"),
  state: {} as { tab?: string }
}));
vi.mock("$app/state", () => ({ page }));

import { getChatQueryParams } from "./getChatQueryParams";

it("does not take the open conversation along to another chat partner", () => {
  const params = getChatQueryParams({ chatPartner: { type: "assistant", id: "a2" } });

  expect(params).toBe("tab=history&type=assistant&id=a2");
});

it("stays on the tab that is shown, not the one the page was opened with", () => {
  page.state.tab = "chat";
  onTestFinished(() => void delete page.state.tab);
  const params = getChatQueryParams({ chatPartner: { type: "assistant", id: "a2" } });

  expect(params).toBe("tab=chat&type=assistant&id=a2");
});

it("names the conversation it is given", () => {
  const params = getChatQueryParams({
    chatPartner: { type: "assistant", id: "a1" },
    conversation: { id: "c2" }
  });

  expect(new URLSearchParams(params).get("session_id")).toBe("c2");
});
