import { expect, it, vi } from "vitest";

vi.mock("$app/state", () => ({
  page: {
    url: new URL("https://eneo.test/spaces/s1/chat/?session_id=c1&tab=chat&type=assistant&id=a1")
  }
}));

import { getChatQueryParams } from "./getChatQueryParams";

it("does not take the open conversation along to another chat partner", () => {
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
