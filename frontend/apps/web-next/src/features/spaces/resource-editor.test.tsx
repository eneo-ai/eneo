// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { renderInApp, testQueryClient } from "@/test/render";
import { expectNoAxeViolations } from "@/test/axe";
import { makeSpace } from "./testing/space-fixture";
import { SpaceProvider } from "./use-space";
import { AssistantEditor } from "../assistants/editor/assistant-editor";
import { AppEditor } from "../apps/editor/app-editor";
import { GroupChatEditor } from "../group-chats/group-chat-editor";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/api-keys/resource-api-keys-section", () => ({
  ResourceApiKeysSection: () => null
}));
vi.mock("@/features/skills/use-can-attach-skills", () => ({ useCanAttachSkills: () => false }));
const api = vi.hoisted(() => ({ POST: vi.fn(), PATCH: vi.fn(), GET: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
const apiFetch = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/base", async (original) => ({ ...(await original<object>()), apiFetch }));
const announce = vi.hoisted(() => vi.fn());
vi.mock("@astryxdesign/core/hooks", async (original) => ({
  ...(await original<object>()),
  useAnnounce: () => announce
}));
const ok = (data: unknown) => ({ data, response: new Response("{}") });
const original = {
  id: "example",
  name: "Bygglov",
  description: "Beskrivning",
  permissions: ["read", "edit", "insight_toggle"],
  published: true,
  attachments: [],
  allowed_attachments: { accepted_file_types: [], limit: { max_files: 10, max_size: 1000 } },
  groups: [],
  websites: [],
  integration_knowledge_list: [],
  mcp_servers: [],
  knowledge_mode: "tool",
  prompt: { text: "Klar", description: "Original" },
  completion_model: null,
  input_fields: [{ type: "text-field", description: "Text" }],
  tools: { assistants: [] },
  allow_mentions: false,
  show_response_label: false,
  insight_enabled: false
};
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  api.GET.mockReset();
  api.POST.mockReset();
  api.PATCH.mockReset();
  apiFetch.mockReset();
  announce.mockReset();
});
function show(kind: "assistants" | "apps" | "group-chats") {
  const client = testQueryClient();
  const space = makeSpace({
    overrides: { completion_models: [], transcription_models: [], mcp_servers: [] }
  });
  client.setQueryData(["spaces", "space-1"], space);
  client.setQueryData([kind, "example"], original);
  api.GET.mockImplementation(async (path: string) =>
    ok(path.includes("/spaces/") ? space : { items: [], rerank_models: [], available: false })
  );
  const save = kind === "assistants" ? api.POST : api.PATCH;
  save.mockImplementation(async (_path: string, { body }) => ok({ ...original, ...body }));
  const view = renderInApp(
    <SpaceProvider routeId="space-1">
      {kind === "assistants" ? (
        <AssistantEditor assistantId="example" />
      ) : kind === "apps" ? (
        <AppEditor appId="example" />
      ) : (
        <GroupChatEditor groupChatId="example" />
      )}
    </SpaceProvider>,
    { queryClient: client, route: "/spaces/space-1/" + kind + "/example/edit" }
  );
  return { ...view, client, save };
}
function field(id: string) {
  return document.getElementById(id) as HTMLInputElement;
}
function change(id: string, value: string) {
  fireEvent.change(field(id), { target: { value } });
}
function saveButton() {
  return screen.getByRole("button", { name: "Spara" });
}
function beforeUnload() {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

it.each(["assistants", "apps"] as const)(
  "keeps %s private across blur, idle, tab changes and unmount",
  async (kind) => {
    const { client, save, unmount } = show(kind);
    const prompt = kind === "apps" ? "app-prompt" : "assistant-prompt";
    vi.useFakeTimers();
    change(prompt, "Halvfärdig");
    fireEvent.blur(field(prompt));
    await act(() => vi.advanceTimersByTimeAsync(3000));
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    fireEvent(document, new Event("visibilitychange"));
    visibility.mockRestore();
    expect(beforeUnload()).toBe(true);
    expect(client.getQueryData([kind, "example"])).toEqual(original);
    unmount();
    expect(beforeUnload()).toBe(false);
    expect(save).not.toHaveBeenCalled();
  }
);

it.each(["assistants", "apps"] as const)(
  "sends one explicit %s update for all sections and omits untouched values",
  async (kind) => {
    const { save, client } = show(kind);
    const id = kind === "apps" ? "app" : "assistant";
    change(id + "-prompt", "Halvfärdig");
    change(id + "-name", " Nytt namn ");
    change(id + "-prompt", "Färdig");
    if (kind === "apps") change("app-input-0-description", "Underlag");
    else fireEvent.click(screen.getByRole("radio", { name: "Inför varje svar" }));
    expect(save).not.toHaveBeenCalled();
    const bar = screen.getByRole("region", { name: "Osparade ändringar" });
    await expectNoAxeViolations(bar);
    fireEvent.click(saveButton());
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save).toHaveBeenCalledWith("/api/v1/" + kind + "/{id}/", {
      params: { path: { id: "example" } },
      body: {
        name: "Nytt namn",
        prompt: kind === "apps" ? { text: "Färdig" } : { text: "Färdig", description: "" },
        ...(kind === "apps"
          ? { input_fields: [{ type: "text-field", description: "Underlag" }] }
          : { knowledge_mode: "inject" })
      }
    });
    await waitFor(() => expect(beforeUnload()).toBe(false));
    expect(client.getQueryData([kind, "example"])).toMatchObject({
      name: "Nytt namn",
      prompt: { text: "Färdig" }
    });
    expect(field(id + "-prompt").value).toBe("Färdig");
  }
);

it("keeps group chat switches local and can discard or save the group together", async () => {
  const { save } = show("group-chats");
  const switches = screen.getAllByRole("switch");
  change("group-chat-name", "Beta");
  fireEvent.click(switches[0]!);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  fireEvent.click(screen.getByRole("button", { name: "Kassera" }));
  expect(field("group-chat-name").value).toBe(original.name);
  expect(switches[0]?.getAttribute("aria-checked")).toBe("false");
  expect(beforeUnload()).toBe(false);
  change("group-chat-name", "Ny grupp");
  fireEvent.click(switches[0]!);
  fireEvent.click(switches[1]!);
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(saveButton());
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith("/api/v1/group-chats/{id}/", {
      params: { path: { id: "example" } },
      body: { name: "Ny grupp", allow_mentions: true, show_response_label: true }
    })
  );
});

it("blocks the whole request on invalid input and retains the draft on failure", async () => {
  const { save } = show("assistants");
  change("assistant-name", " ");
  change("assistant-prompt", "Ändrad");
  fireEvent.click(saveButton());
  expect(save).not.toHaveBeenCalled();
  change("assistant-name", original.name);
  save.mockRejectedValueOnce(new Error("offline"));
  fireEvent.click(saveButton());
  await screen.findByRole("link", { name: "Kunde inte spara ändringarna" });
  expect(beforeUnload()).toBe(true);
  expect(field("assistant-prompt").value).toBe("Ändrad");
  fireEvent.click(saveButton());
  await waitFor(() => expect(beforeUnload()).toBe(false));
  expect(save).toHaveBeenCalledTimes(2);
  expect(save.mock.calls[0]?.[1]).toEqual(save.mock.calls[1]?.[1]);
});

it("retains a newer edit, even a return to the original, after a slow save", async () => {
  const { save } = show("assistants");
  const request = Promise.withResolvers<ReturnType<typeof ok>>();
  save.mockImplementationOnce(() => request.promise);
  change("assistant-prompt", "Mellanversion");
  fireEvent.click(saveButton());
  fireEvent.click(saveButton());
  change("assistant-prompt", original.prompt.text);
  await act(async () =>
    request.resolve(ok({ ...original, prompt: { text: "Mellanversion", description: "" } }))
  );
  await waitFor(() => expect(screen.queryByText("Sparar…")).toBeNull());
  expect(field("assistant-prompt").value).toBe(original.prompt.text);
  expect(save).toHaveBeenCalledTimes(1);
  fireEvent.click(saveButton());
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
  expect(save.mock.calls[1]?.[1].body).toEqual({ prompt: { text: "Klar", description: "" } });
});

it.each([
  ["assistants", "assistant-name"],
  ["apps", "app-name"],
  ["group-chats", "group-chat-name"]
] as const)("announces once that changes to %s are saved", async (kind, name) => {
  show(kind);
  change(name, "Nytt namn");
  fireEvent.click(saveButton());
  await waitFor(() => expect(beforeUnload()).toBe(false));
  await waitFor(() => expect(announce.mock.calls).toEqual([["Alla ändringar sparade"]]));

  // Taking back the next edit saves nothing.
  change(name, "Ett till namn");
  await waitFor(() => expect(beforeUnload()).toBe(true));
  vi.spyOn(window, "confirm").mockReturnValue(true);
  fireEvent.click(screen.getByRole("button", { name: "Kassera" }));
  await waitFor(() => expect(beforeUnload()).toBe(false));
  expect(announce.mock.calls.slice(1)).toEqual([["Ändringarna ignorerades."]]);
});

it("shows an icon upload as one, and does not call it saved when it fails", async () => {
  show("assistants");
  change("assistant-name", "Nytt namn");
  fireEvent.click(saveButton());
  await waitFor(() => expect(announce).toHaveBeenCalledTimes(1));
  const upload = Promise.withResolvers<{ ok: boolean; status: number }>();
  apiFetch.mockReturnValue(upload.promise);
  const input = document.querySelector<HTMLInputElement>("input[type=file][accept*=image]")!;
  fireEvent.change(input, {
    target: { files: [new File(["x"], "ikon.png", { type: "image/png" })] }
  });
  expect(await screen.findAllByText("Laddar upp...")).not.toHaveLength(0);
  expect(screen.queryByText("Sparar…")).toBeNull();

  await act(async () => upload.resolve({ ok: false, status: 500 }));

  await waitFor(() => expect(screen.queryByText("Laddar upp...")).toBeNull());
  expect(announce).toHaveBeenCalledTimes(1);
});
