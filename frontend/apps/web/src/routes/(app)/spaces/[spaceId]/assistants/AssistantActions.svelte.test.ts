import type { AssistantSparse } from "@eneo/eneo-js";
import { tick } from "svelte";
import { readable, writable } from "svelte/store";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import "../../../../../app.css";
import AssistantActions from "./AssistantActions.svelte";

const specialist: AssistantSparse = {
  id: "it",
  name: "IT",
  type: "assistant",
  published: true,
  permissions: ["delete", "publish"],
  completion_model_id: "tools"
};

function spaceWithLeads(...names: string[]) {
  const assistants = [
    specialist,
    ...names.map((name, index) => ({
      ...specialist,
      id: `lead-${index}`,
      name,
      configured_specialist_ids: [specialist.id]
    }))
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

const currentSpace = writable(spaceWithLeads("Desk"));
vi.mock("$lib/features/spaces/SpacesManager", () => ({
  getSpacesManager: () => ({ state: { currentSpace, accessibleSpaces: readable([]) } })
}));
vi.mock("$lib/core/Eneo", () => ({ getEneo: () => ({ assistants: {} }) }));
vi.mock("$lib/features/api-keys/expiringKeysStore", () => ({
  getExpiringKeysStore: () => ({ forceRefresh: vi.fn() })
}));

it("names the personal assistant in the delete dialog when it is the only one using IT", async () => {
  const personal = {
    ...spaceWithLeads(),
    personal: true,
    default_assistant: { id: "default", name: "Default", specialists: [{ id: specialist.id }] }
  };
  currentSpace.set(personal);
  render(AssistantActions, { assistant: specialist });
  await page.getByRole("button", { name: m.actions() }).click();
  await page.getByRole("menuitem", { name: m.delete() }).click();
  await expect
    .element(page.getByRole("alertdialog"))
    .toHaveAccessibleDescription(
      expect.stringContaining(m.assistant_delete_consulters({ names: m.personal_assistant() }))
    );
});

it("reads specialist relations only when the unpublish dialog opens", async () => {
  const action = m.unpublish();
  const notice = (name: string) => m.specialist_removal_blocks_chat({ names: name });
  const space = spaceWithLeads("Desk");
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

  const refreshed = spaceWithLeads("Guide");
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

it.each([
  { action: m.unpublish(), role: "dialog" as const },
  { action: m.delete(), role: "alertdialog" as const }
])("keeps $action reachable with a long list on a phone", async ({ action, role }) => {
  const names = Array.from({ length: 15 }, (_, i) => `Samordnare för verksamhetsområde ${i + 1}`);
  const longName = "Informationssäkerhetskoordinatorn_för_kommunens_fastighetsbolag";
  names.push(longName);
  const before = { width: window.innerWidth, height: window.innerHeight };
  await page.viewport(320, 568);
  try {
    currentSpace.set(spaceWithLeads(...names));
    render(AssistantActions, { assistant: specialist });
    await page.getByRole("button", { name: m.actions() }).click();
    await page.getByRole("menuitem", { name: action }).click();
    const dialog = page.getByRole(role);
    await expect.element(dialog).toHaveAccessibleDescription(expect.stringContaining(longName));
    const warning = dialog.getByText(longName, { exact: false }).first().element();
    expect(warning.scrollWidth).toBeLessThanOrEqual(warning.clientWidth);
    const confirm = dialog.getByRole("button", { name: action, exact: true }).element();
    await expect
      .poll(() => {
        const { x, y, width, height } = confirm.getBoundingClientRect();
        return confirm.contains(document.elementFromPoint(x + width / 2, y + height / 2));
      })
      .toBe(true);
    await dialog.getByRole("button", { name: m.cancel() }).click();
    await expect.element(dialog).not.toBeInTheDocument();
  } finally {
    await page.viewport(before.width, before.height);
  }
});
