import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { writable } from "svelte/store";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

const TOOLS = "model-with-tools";

function assistant(name: string, published: boolean, specialist_ids: string[] = []) {
  return { id: name, name, published, specialist_ids, completion_model_id: TOOLS };
}

const space = writable({
  personal: false,
  organization: false,
  completion_models: [{ id: TOOLS, supports_tool_calling: true }],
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
      .toHaveTextContent(m.specialists_none_published_notice({ name: "Lead" }));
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

    showSpace([assistant("Lead", true, ["IT"]), assistant("IT", false)]);
    await rerender({ consults: false });
    await expect.element(page.getByRole("status")).toHaveTextContent("");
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
});
