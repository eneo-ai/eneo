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
      url: new URL("https://app.example/widget"),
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
            get: vi.fn(),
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
  test("opens only the requested widget and rejects mismatched routes", async () => {
    const { event: visit } = event(["widgets"]);
    const { widgets } = (await visit.parent()).eneo;
    const active = { id: "live", target_id: "assistant-1", space_id: "space-1", status: "active" };
    const draft = { ...active, id: "draft", status: "draft" };
    widgets.list.mockResolvedValue([draft, active]);
    expect(await load(visit as never)).toMatchObject({ widget: null, choices: [draft, active] });
    visit.url.searchParams.set("widget", "live");
    widgets.get.mockResolvedValue(active);
    expect(await load(visit as never)).toMatchObject({ widget: active, choices: [] });
    expect(widgets.get).toHaveBeenCalledWith({ id: "live" });
    expect(widgets.list).toHaveBeenCalledTimes(1);
    for (const override of [
      { id: "other" },
      { target_id: "other" },
      { space_id: "other" },
      { status: "archived" }
    ]) {
      widgets.get.mockResolvedValue({ ...active, ...override });
      expect(await load(visit as never)).toMatchObject({
        widget: null,
        choices: [],
        selectedWidgetId: "live"
      });
    }
  });
  test("a malformed selection cannot fall through to a different widget", async () => {
    const { event: visit } = event(["widgets"]);
    visit.url.searchParams.set("widget", "../");
    expect(await load(visit as never)).toMatchObject({
      widget: null,
      choices: [],
      selectedWidgetId: "../"
    });
    expect((await visit.parent()).eneo.widgets.get).not.toHaveBeenCalled();
  });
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
