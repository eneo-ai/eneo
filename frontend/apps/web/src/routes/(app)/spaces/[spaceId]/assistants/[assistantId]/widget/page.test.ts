import { describe, expect, test, vi } from "vitest";
import { load } from "./+page";

function event(permissions: string[]) {
  const policy = { max_daily_token_budget: 5000 };
  const get = vi.fn().mockResolvedValue(policy);
  return {
    get,
    policy,
    event: {
      params: { spaceId: "space-1", assistantId: "assistant-1" },
      data: { release: null },
      parent: vi.fn().mockResolvedValue({
        user: { roles: [{ permissions }], predefined_roles: [] },
        currentSpace: {
          id: "space-1",
          applications: {
            assistants: { items: [{ id: "assistant-1", name: "Orchestrator", published: true }] }
          }
        },
        eneo: {
          widgets: {
            list: vi.fn().mockResolvedValue([]),
            policy: { get },
            templates: { list: vi.fn().mockResolvedValue([]) }
          }
        }
      })
    }
  };
}

describe("assistant widget loader", () => {
  test("an editor with the widgets permission gets the organisation's policy too", async () => {
    const { event: loadEvent, get, policy } = event(["widgets"]);
    const result = await load(loadEvent as never);
    expect(get).toHaveBeenCalledTimes(1);
    expect(result).toMatchObject({
      isAdmin: false,
      policy,
      assistant: { id: "assistant-1", name: "Orchestrator" }
    });
  });

  test("a target outside the reader's space is unavailable", async () => {
    const { event: loadEvent } = event(["widgets"]);
    loadEvent.params.assistantId = "other-assistant";
    await expect(load(loadEvent as never)).rejects.toMatchObject({ status: 404 });
  });

  test("an unreadable policy leaves the server to enforce it", async () => {
    const { event: loadEvent, get } = event(["widgets", "admin"]);
    get.mockRejectedValueOnce(new Error("forbidden"));
    const result = await load(loadEvent as never);
    expect(result).toMatchObject({ isAdmin: true, policy: null });
  });
});
