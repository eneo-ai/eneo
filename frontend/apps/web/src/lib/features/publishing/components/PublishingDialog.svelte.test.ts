import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { readable, writable } from "svelte/store";
import { describe, expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import { getLocale } from "$lib/paraglide/runtime";

const TOOLS = "model-with-tools";

function assistant(name: string, published: boolean, specialist_ids: string[] = []) {
  return { id: name, name, published, specialist_ids, completion_model_id: TOOLS };
}

const assistants = [
  assistant("Desk", true, ["IT"]),
  assistant("Guide", true, ["IT", "HR"]),
  assistant("Draft lead", false, ["Legal"]),
  assistant("IT", true),
  assistant("HR", true),
  assistant("Legal", false)
];

vi.mock("$lib/features/spaces/SpacesManager", () => ({
  getSpacesManager: () => ({
    refreshCurrentSpace: vi.fn(),
    state: {
      currentSpace: readable({
        personal: false,
        organization: false,
        completion_models: [{ id: TOOLS, supports_tool_calling: true }],
        applications: { assistants }
      })
    }
  })
}));
vi.mock("$lib/features/api-keys/expiringKeysStore", () => ({
  getExpiringKeysStore: () => ({ forceRefresh: vi.fn() })
}));

import PublishingDialog from "./PublishingDialog.svelte";

const endpoints = { publish: vi.fn(), unpublish: vi.fn() };

function open(resource: { id: string; name: string; published: boolean }) {
  render(PublishingDialog, {
    resource,
    endpoints,
    openController: writable(true),
    resourceKind: "assistant"
  });
  return page.getByRole("dialog");
}

describe("PublishingDialog for an assistant with specialists", () => {
  it("says before publishing that viewers are refused while no specialist is published", async () => {
    const dialog = open({ id: "Draft lead", name: "Draft lead", published: false });
    await expect
      .element(dialog)
      .toHaveAccessibleDescription(
        expect.stringContaining(m.specialists_none_published_notice({ name: "Draft lead" }))
      );
  });

  it("names the orchestrators a specialist leaves and those left without one", async () => {
    const dialog = open({ id: "IT", name: "IT", published: true });
    const names = new Intl.ListFormat(getLocale(), { type: "conjunction" }).format([
      "Desk",
      "Guide"
    ]);
    await expect
      .element(dialog)
      .toHaveTextContent(m.specialist_unpublish_consulters({ name: "IT", names }));
    await expect
      .element(dialog)
      .toHaveTextContent(m.specialist_unpublish_stranded({ names: "Desk" }));
  });

  it("adds nothing when publishing an assistant without specialists", async () => {
    const dialog = open({ id: "Legal", name: "Legal", published: false });
    await expect
      .element(dialog)
      .toHaveAccessibleDescription(m.do_you_want_to_publish({ name: "Legal" }));
  });
});
