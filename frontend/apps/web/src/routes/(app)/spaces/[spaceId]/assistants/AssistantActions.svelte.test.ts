import type { AssistantSparse } from "@eneo/eneo-js";
import { tick } from "svelte";
import { readable, writable } from "svelte/store";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import AssistantActions from "./AssistantActions.svelte";

const specialist: AssistantSparse = {
  id: "it",
  name: "IT",
  type: "assistant",
  published: true,
  permissions: ["delete", "publish"],
  completion_model_id: "tools"
};

function spaceWithLead(name: string) {
  const assistants = [
    specialist,
    { ...specialist, id: "lead", name, specialist_ids: [specialist.id] }
  ];
  return {
    id: "space",
    personal: false,
    organization: false,
    completion_models: [{ id: "tools", can_access: true, supports_tool_calling: true }],
    applications: {
      get assistants() {
        return assistants;
      }
    }
  };
}

const currentSpace = writable(spaceWithLead("Desk"));
vi.mock("$lib/features/spaces/SpacesManager", () => ({
  getSpacesManager: () => ({ state: { currentSpace, accessibleSpaces: readable([]) } })
}));
vi.mock("$lib/core/Eneo", () => ({ getEneo: () => ({ assistants: {} }) }));
vi.mock("$lib/features/api-keys/expiringKeysStore", () => ({
  getExpiringKeysStore: () => ({ forceRefresh: vi.fn() })
}));

it.each([
  { action: m.move(), notice: (name: string) => m.assistant_move_consulters({ names: name }) },
  {
    action: m.unpublish(),
    notice: (name: string) => m.specialist_unpublish_stranded({ names: name })
  }
])("reads specialist relations only when the $action dialog opens", async ({ action, notice }) => {
  const space = spaceWithLead("Desk");
  const reads = vi.spyOn(space.applications, "assistants", "get");
  currentSpace.set(space);
  render(AssistantActions, { assistant: specialist });
  await page.getByRole("button", { name: m.actions() }).click();
  expect(reads).not.toHaveBeenCalled();
  await page.getByRole("menuitem", { name: action }).click();
  const dialog = page.getByRole("dialog");
  await expect.element(dialog).toHaveAccessibleDescription(expect.stringContaining(notice("Desk")));
  await dialog.getByRole("button", { name: m.cancel() }).click();
  await expect.element(dialog).not.toBeInTheDocument();

  const refreshed = spaceWithLead("Guide");
  const refreshedReads = vi.spyOn(refreshed.applications, "assistants", "get");
  currentSpace.set(refreshed);
  await tick();
  expect(refreshedReads).not.toHaveBeenCalled();
  await page.getByRole("button", { name: m.actions() }).click();
  await page.getByRole("menuitem", { name: action }).click();
  await expect
    .element(dialog)
    .toHaveAccessibleDescription(expect.stringContaining(notice("Guide")));
});
