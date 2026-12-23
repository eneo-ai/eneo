// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { renderInApp, testQueryClient } from "@/test/render";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import type { Space } from "@/features/spaces/space";
import { AssistantEditor } from "./assistant-editor";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/spaces/use-space", async () => {
  const { useSpaceFromQuery } = await import("@/features/spaces/testing/space-query");
  return { useSpace: () => useSpaceFromQuery(() => state.space) };
});
const state = vi.hoisted(() => ({ space: null as unknown as Space }));
vi.mock("@/features/skills/use-can-attach-skills", () => ({ useCanAttachSkills: () => false }));
vi.mock("@/features/api-keys/resource-api-keys-section", () => ({
  ResourceApiKeysSection: () => null
}));
const post = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/browser", () => ({ browserApi: { POST: post } }));
vi.mock("./general-section", () => ({ GeneralSection: () => null }));
vi.mock("./instructions-section", () => ({ InstructionsSection: () => null }));
vi.mock("./knowledge-section", () => ({ KnowledgeSection: () => null }));
vi.mock("./mcp-section", () => ({ McpSection: () => null }));
vi.mock("./capabilities-section", () => ({
  CapabilitiesSection: () => null,
  selectedCapabilities: () => []
}));
vi.mock("./attachments-section", () => ({ AttachmentsSection: () => null }));
vi.mock("./security-section", () => ({ SecuritySection: () => null }));
vi.mock("./publishing-section", () => ({ PublishingSection: () => null }));
afterEach(cleanup);

it("keeps the ordinary chat warning after a failed model change until a retry saves it", async () => {
  const tools = {
    id: "tools",
    name: "Verktygsmodell",
    supports_tool_calling: true,
    can_access: true
  };
  const plain = { id: "plain", name: "Textmodell", supports_tool_calling: false, can_access: true };
  const assistant = {
    id: "lead",
    name: "Samordnaren",
    published: true,
    permissions: ["edit"],
    completion_model: tools,
    groups: [],
    websites: [],
    integration_knowledge_list: [],
    mcp_servers: [],
    attachments: [],
    specialists: [{ id: "hr", handle: "HR" }]
  };
  state.space = makeSpace({
    assistants: [assistant, { id: "hr", name: "HR", published: false }],
    overrides: { completion_models: [tools, plain] }
  });
  const queryClient = testQueryClient();
  queryClient.setQueryData(["assistants", assistant.id], assistant);
  post.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({
    data: { ...assistant, completion_model: plain },
    response: new Response("{}")
  });
  renderInApp(<AssistantEditor assistantId={assistant.id} />, {
    queryClient,
    route: "/spaces/space-1/assistants/lead/edit"
  });
  const warning = /Samordnaren kan inte svara i vanliga chattar/;
  const chosenModelNote = /Med vald modell svarar assistenten på egen hand/;
  expect(screen.getByText(warning)).toBeTruthy();
  expect(screen.queryByText(chosenModelNote)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Verktygsmodell/ }));
  fireEvent.click(await screen.findByRole("option", { name: /Textmodell/ }));
  // The section speaks of the chosen model at once; the warning is about the saved one.
  expect(screen.getByText(chosenModelNote)).toBeTruthy();
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  await screen.findByText("Kunde inte spara ändringarna", { selector: "a" });
  const retry = screen.getByRole("button", { name: "Spara" });
  expect(screen.getByText(warning)).toBeTruthy();
  fireEvent.click(retry);
  await waitFor(() => expect(screen.queryByText(warning)).toBeNull());
});

it("lists its sections on a phone's index under the same groups as the app editor", () => {
  state.space = makeSpace();
  const queryClient = testQueryClient();
  queryClient.setQueryData(["assistants", "assistant-1"], {
    id: "assistant-1",
    name: "Bygglov",
    permissions: ["read", "edit", "publish"],
    groups: [],
    websites: [],
    integration_knowledge_list: [],
    mcp_servers: [],
    attachments: [],
    prompt: null,
    completion_model: null
  });
  renderInApp(<AssistantEditor assistantId="assistant-1" />, {
    queryClient,
    route: "/spaces/space-1/assistants/assistant-1/edit"
  });

  const groups = [...document.querySelectorAll("[data-editor-index] > div")].map((group) => [
    group.querySelector("h2")?.textContent,
    [...group.querySelectorAll("[data-editor-row]")].map((row) =>
      row.getAttribute("data-editor-row")
    )
  ]);
  // The side list links to #specialists: one element carries the id, and it is the section.
  const specialists = document.querySelectorAll("#specialists");
  expect(specialists).toHaveLength(1);
  expect(specialists[0]?.getAttribute("data-editor-section")).toBe("specialists");
  // A section is listed under the heading of the card it opens.
  expect(specialists[0]?.querySelector("h2")?.textContent).toBe("Specialister");
  const row = document.querySelector('[data-editor-row="specialists"]');
  expect(row?.textContent).toContain("Specialister");
  expect(row?.textContent).toContain("Inga valda");
  expect(document.querySelector('[data-editor-row="mcp"]')?.textContent).toContain("MCP-servrar");
  expect(groups).toEqual([
    ["Innehåll", ["general", "instructions", "knowledge", "mcp", "specialists", "attachments"]],
    ["Modell och funktioner", ["ai", "capabilities"]],
    ["Åtkomst", ["security", "api-keys", "widget", "publishing"]]
  ]);
});
