import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { writable } from "svelte/store";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

const TOOLS = "model-with-tools";

function assistant(name: string, published: boolean, specialist_ids: string[] = []) {
  return {
    id: name,
    name,
    published,
    specialist_ids,
    completion_model_id: TOOLS,
    description: name
  };
}

const space = writable({
  personal: false,
  organization: false,
  completion_models: [{ id: TOOLS, can_access: true, supports_tool_calling: true }],
  applications: { assistants: [] as ReturnType<typeof assistant>[] }
});

vi.mock("$lib/features/spaces/SpacesManager", () => ({
  getSpacesManager: () => ({ state: { currentSpace: space } })
}));

import SpecialistList from "./SpecialistList.svelte";

const specialist = (id: string) => ({
  id,
  handle: id,
  default_description: `${id} help`,
  user_description: null
});

function showSpace(assistants: ReturnType<typeof assistant>[], personal = false) {
  space.update((current) => ({ ...current, personal, applications: { assistants } }));
}

const removeButton = (name: string) =>
  page.getByRole("button", { name: `${m.remove_specialist()} ${name}` });

describe("SpecialistList", () => {
  beforeEach(() => showSpace([]));

  it("marks draft specialists and tells what viewers miss once the orchestrator is published", async () => {
    showSpace([
      assistant("Lead", true, ["IT", "HR"]),
      assistant("IT", false),
      assistant("HR", true)
    ]);
    render(SpecialistList, {
      specialists: [specialist("IT"), specialist("HR")],
      assistant: { id: "Lead", name: "Lead" },
      consults: true
    });

    const rows = page.getByRole("listitem");
    await expect.element(rows.nth(0)).toHaveTextContent(m.draft());
    await expect.element(rows.nth(1)).not.toHaveTextContent(m.draft());
    await expect
      .element(page.getByRole("status"))
      .toHaveTextContent(m.specialists_drafts_notice({ names: "IT" }));
    await expectNoAxeViolations();
  });

  it("warns that viewers are refused when no specialist is published", async () => {
    showSpace([assistant("Lead", true, ["IT"]), assistant("IT", false)]);
    render(SpecialistList, {
      specialists: [specialist("IT")],
      assistant: { id: "Lead", name: "Lead" },
      consults: true
    });

    await expect
      .element(page.getByRole("status"))
      .toHaveTextContent(m.specialists_none_available_notice({ name: "Lead" }));
  });

  it("distinguishes unsaved specialist changes from the configuration viewers use", async () => {
    const saved = [specialist("IT"), specialist("HR")];
    showSpace([
      assistant("Lead", true, ["IT", "HR"]),
      assistant("IT", false),
      assistant("HR", true)
    ]);
    const { rerender } = render(SpecialistList, {
      specialists: saved,
      assistant: { id: "Lead", name: "Lead" },
      consults: true
    });
    const status = page.getByRole("status");
    await expect.element(status).toHaveTextContent(m.specialists_drafts_notice({ names: "IT" }));

    await removeButton("HR").click();
    await rerender({ preview: true });
    const afterSave = m.specialists_none_available_after_save({ name: "Lead" });
    await expect.element(status).toHaveTextContent(afterSave);

    // Discard restores the saved selection.
    await rerender({ specialists: saved, preview: false });
    await expect.element(status).toHaveTextContent(m.specialists_drafts_notice({ names: "IT" }));

    // A changed model can also enable consulting before the editor saves.
    await rerender({ consults: false });
    await expect.element(status).toBeEmptyDOMElement();
    await rerender({ consults: true, preview: true });
    await expect
      .element(status)
      .toHaveTextContent(m.specialists_drafts_after_save({ names: "IT" }));

    await removeButton("HR").click();
    await expect.element(status).toHaveTextContent(afterSave);
    await rerender({ preview: false });
    await expect
      .element(status)
      .toHaveTextContent(m.specialists_none_available_notice({ name: "Lead" }));
  });

  it("keeps quiet while the orchestrator is a draft or does not consult", async () => {
    showSpace([assistant("Lead", false, ["IT"]), assistant("IT", false)]);
    const { rerender } = render(SpecialistList, {
      specialists: [specialist("IT")],
      assistant: { id: "Lead", name: "Lead" },
      consults: true
    });
    await expect.element(page.getByRole("listitem")).toHaveTextContent(m.draft());
    await expect.element(page.getByRole("status")).toHaveTextContent("");

    showSpace([assistant("Lead", true, ["IT"]), assistant("IT", false), assistant("HR", false)]);
    await rerender({ consults: false });
    await expect.element(page.getByRole("status")).toBeEmptyDOMElement();
    await expect.element(page.getByRole("listitem")).not.toHaveTextContent(m.draft());
    await page.getByRole("button", { name: m.add_specialist() }).click();
    await page.getByRole("button", { name: m.choose_a_specialist_to_add() }).click();
    await expect.element(page.getByRole("option", { name: "HR", exact: true })).toBeVisible();

    await rerender({ consults: true });
    await expect
      .element(
        page.getByRole("option", { name: m.specialist_option_draft({ name: "HR" }), exact: true })
      )
      .toBeVisible();
  });

  it("shows no draft status where nobody is limited to published assistants", async () => {
    showSpace([assistant("Lead", false, ["IT"]), assistant("IT", false)], true);
    render(SpecialistList, {
      specialists: [specialist("IT")],
      assistant: { id: "Lead", name: "Lead" },
      consults: true
    });

    await expect.element(page.getByRole("listitem")).not.toHaveTextContent(m.draft());
  });

  it("keeps keyboard focus in the list when a specialist is removed", async () => {
    render(SpecialistList, { specialists: [specialist("Barista"), specialist("Gardener")] });
    await expect
      .element(page.getByRole("button", { name: `${m.edit_specialist()} Barista` }))
      .toBeVisible();

    await removeButton("Barista").click();
    await expect.element(removeButton("Gardener")).toHaveFocus();

    await removeButton("Gardener").click();
    await expect.element(page.getByRole("button", { name: m.add_specialist() })).toHaveFocus();
    expect(page.getByRole("listitem").elements()).toHaveLength(0);
  });

  it("adds an assistant chosen with the keyboard", async () => {
    showSpace([assistant("Cook", true)]);
    render(SpecialistList, { specialists: [specialist("Barista"), specialist("Gardener")] });

    await page.getByRole("button", { name: m.add_specialist() }).click();
    const dialog = page.getByRole("dialog");
    const picker = dialog.getByRole("button", { name: m.choose_a_specialist_to_add() });
    await expect.element(picker).toHaveFocus();

    await userEvent.keyboard("{Enter}");
    await expect.element(page.getByRole("option", { name: /Cook/ })).toBeVisible();
    await userEvent.keyboard("{ArrowDown}");
    await userEvent.keyboard("{Enter}");
    await expect.element(picker).toHaveTextContent("Cook");

    await dialog.getByRole("button", { name: m.add_specialist() }).click();
    await expect.element(page.getByRole("listitem").nth(2)).toHaveTextContent("Cook");
  });
});
