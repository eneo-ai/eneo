import type { Space } from "@eneo/eneo-js";
import { expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { m } from "$lib/paraglide/messages";
import TemplateCreateDialogTestHost from "./TemplateCreateDialogTestHost.svelte";

const goto = vi.hoisted(() => vi.fn());
vi.mock("$app/navigation", () => ({ goto, invalidate: vi.fn() }));

type CompletionModels = Space["completion_models"];

function space(completionModels: CompletionModels): Space {
  return {
    id: "space",
    name: "Citizen service",
    description: null,
    personal: false,
    organization: false,
    organization_space_id: null,
    embedding_models: [],
    completion_models: completionModels,
    transcription_models: [],
    knowledge: {
      groups: { items: [], count: 0 },
      websites: { items: [], count: 0 },
      integration_knowledge_list: { items: [], count: 0 }
    },
    members: { items: [], count: 0 },
    group_members: { items: [], count: 0 },
    skill_permissions: [],
    available_roles: [],
    security_classification: null
  };
}

async function openDialog(completionModels: CompletionModels) {
  const fetch = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) =>
    Response.json(init?.method === "POST" ? { id: "app" } : space(completionModels), {
      headers: { "x-requested": String(url) }
    })
  );
  render(TemplateCreateDialogTestHost, { space: space(completionModels), fetch });
  await page.getByRole("button", { name: m.create_app() }).click();
  const dialog = page.getByRole("dialog", { name: m.create_app() });
  const create = dialog.getByRole("button", { name: `${m.create()} ${m.resource_app()}` });
  return { fetch, dialog, create };
}

it("creates an app in a space without a transcription model", async () => {
  const { fetch, dialog, create } = await openDialog([
    { id: "gpt", name: "GPT" }
  ] as CompletionModels);
  await expect.element(dialog.getByText(m.warning())).not.toBeInTheDocument();

  await dialog.getByRole("textbox", { name: m.assistant_name() }).fill("Shorten a letter");
  await create.click();

  await expect.poll(() => goto.mock.calls).toEqual([["/spaces/space/apps/app/edit?next=default"]]);
  const [url, init] = fetch.mock.calls[0];
  expect(String(url)).toContain("/api/v1/spaces/space/applications/apps/");
  expect(JSON.parse(String(init?.body))).toMatchObject({ name: "Shorten a letter" });
});

it("creates none without a completion model, and says so", async () => {
  const { dialog, create } = await openDialog([]);

  await expect.element(dialog.getByText(m.completion_models_warning_app())).toBeVisible();
  await expect.element(create).toBeDisabled();
});
