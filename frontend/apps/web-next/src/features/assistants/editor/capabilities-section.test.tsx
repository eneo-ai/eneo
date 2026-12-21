// @vitest-environment jsdom
import { ResourceEditor, EditorSaveBar } from "@/features/spaces/resource-editor";
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Assistant } from "./use-assistant";

const update = vi.hoisted(() => vi.fn().mockResolvedValue({}));
const templates = vi.hoisted(() =>
  vi.fn(async () => ({ data: { items: [] }, response: new Response() }))
);
vi.mock("@/lib/api/browser", () => ({ browserApi: { GET: templates } }));
vi.mock("@/features/spaces/use-space", () => ({
  useSpace: () => ({
    space: { enabled_capabilities: ["web_search", "image_generation"], completion_models: [] }
  })
}));
vi.mock("use-intl", () => ({ useTranslations: () => (key: string) => key }));

import { CapabilitiesSection } from "./capabilities-section";

afterEach(() => {
  cleanup();
  update.mockReset();
  update.mockResolvedValue({});
});

function show(value: Assistant) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ResourceEditor save={update}>
        <CapabilitiesSection assistant={value} />
        <EditorSaveBar />
      </ResourceEditor>
    </QueryClientProvider>
  );
}

const assistant = (
  enabled: ("web_search" | "image_generation")[],
  available: boolean,
  supportsToolCalling = true
) =>
  ({
    id: "assistant",
    permissions: ["edit"],
    enabled_capabilities: enabled,
    available_capabilities: [
      { purpose: "web_search", available },
      { purpose: "image_generation", available }
    ],
    completion_model: { id: "model", supports_tool_calling: supportsToolCalling }
  }) as Assistant;

describe("assistant capabilities", () => {
  it("saves the complete selection when enabling a function", async () => {
    show(assistant(["image_generation"], true));
    fireEvent.click(screen.getByRole("switch", { name: "web_search" }));
    expect(update).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "save" }));
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith({
        enabled_capabilities: ["image_generation", "web_search"]
      })
    );
  });

  it("lets editors disable a function whose provider became unavailable", async () => {
    show(assistant(["web_search"], false));
    const web = screen.getByRole("switch", { name: "web_search" });
    const image = screen.getByRole("switch", { name: "image_generation" });
    expect(web.hasAttribute("disabled")).toBe(false);
    expect(image.hasAttribute("disabled")).toBe(true);
    fireEvent.click(web);
    expect(update).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "save" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith({ enabled_capabilities: [] }));
  });

  it("blocks newly enabling a function with a model that cannot call tools", () => {
    show(assistant(["web_search"], true, false));
    // The saved function can still be switched off; the other cannot be switched on.
    expect(screen.getByRole("switch", { name: "web_search" }).hasAttribute("disabled")).toBe(false);
    const image = screen.getByRole("switch", { name: "image_generation" });
    expect(image.hasAttribute("disabled")).toBe(true);
    expect(screen.getByText("tools_readiness_model_no_tool_calling")).toBeTruthy();
    expect(screen.queryByText("model_does_not_support_tools")).toBeNull();
  });

  it("keeps focus while editing and drops reverted changes", async () => {
    update.mockReturnValue(new Promise(() => {}));
    show(assistant([], true));
    const web = screen.getByRole("switch", { name: "web_search" });
    web.focus();

    fireEvent.click(web);

    expect(web.getAttribute("aria-checked")).toBe("true");
    expect(document.activeElement).toBe(web);
    fireEvent.click(web);
    expect(screen.queryByRole("button", { name: "save" })).toBeNull();
    expect(update).not.toHaveBeenCalled();
  });
});

it("shows the governed chat default separately from policy availability", () => {
  show({
    ...assistant(["web_search", "image_generation"], true),
    effective_config: {
      models_enforced: false,
      available_models: [],
      locked_model: null,
      default_model: null,
      prompt_locked: false,
      default_reasoning_effort: null,
      reasoning_effort_user_configurable: false,
      available_mcp_servers: [],
      default_disabled_mcp_server_ids: [],
      mcp_enforced: true,
      enabled_capabilities: ["web_search", "image_generation"],
      default_disabled_capabilities: ["image_generation"],
      available_capabilities: [
        { purpose: "web_search", available: true },
        { purpose: "image_generation", available: true }
      ]
    }
  } as Assistant);
  expect(screen.getByText("functions_default_on")).toBeTruthy();
  expect(screen.getByText("functions_default_off")).toBeTruthy();
  expect(screen.getByRole("switch", { name: "image_generation" }).hasAttribute("disabled")).toBe(
    true
  );
});

it("shows the persisted template mode only while file creation is enabled", async () => {
  const value = {
    ...assistant([], true),
    document_template: { mode: "builtin" as const, template_id: null }
  };
  show(value);
  expect(screen.queryByText("document_template_status")).toBeNull();
  expect(templates).not.toHaveBeenCalled();
  cleanup();
  show({ ...value, enabled_capabilities: ["file_creation"] });
  expect(await screen.findByText("document_template_status")).toBeTruthy();
  expect(update).not.toHaveBeenCalled();
});
