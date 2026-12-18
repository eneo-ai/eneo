import { EneoError, type CompletionModel } from "@eneo/eneo-js";
import { writable } from "svelte/store";
import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { m } from "$lib/paraglide/messages";
import EditModelDialog from "./EditModelDialog.svelte";
import "../../../../app.css";

const updateCompletion = vi.hoisted(() => vi.fn(async () => ({})));
vi.mock("$app/navigation", () => ({ invalidate: vi.fn(), goto: vi.fn() }));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({
    tenantModels: { updateCompletion, updateEmbedding: updateCompletion },
    modelProviders: {
      getModelDefaults: async () => ({
        found: true,
        mode: "embedding",
        output_vector_size: 1536,
        max_input_tokens: 8191,
        input_cost_per_token: 0.000002
      })
    }
  })
}));
vi.mock("$lib/features/security-classifications/SecurityContext", () => ({
  getSecurityContext: () => ({ security_classifications: [] })
}));

const model: CompletionModel = {
  id: "original",
  name: "private-deployment",
  max_input_tokens: 10000,
  token_limit: 10000,
  supported_model_kwargs: {},
  max_output_tokens: 2000,
  is_deprecated: false,
  reasoning: false,
  vision: false,
  input_cost_per_token: "0",
  output_cost_per_token: "0.0000075"
};
afterEach(() => vi.clearAllMocks());

async function changeId() {
  render(EditModelDialog, {
    model,
    type: "completionModel",
    openController: writable(true)
  });
  const identifier = page.getByPlaceholder(m.model_identifier_placeholder_completion());
  await identifier.fill("new-deployment");
  return identifier;
}

it("clears both prices when saving a different model ID", async () => {
  await changeId();
  await page.getByRole("button", { name: m.save(), exact: true }).click();
  expect(updateCompletion).toHaveBeenCalledExactlyOnceWith(
    { id: model.id },
    expect.objectContaining({
      name: "new-deployment",
      input_cost_per_token: null,
      output_cost_per_token: null
    })
  );
});

it("restores the original zero and custom rates after undoing an ID change", async () => {
  const identifier = await changeId();
  await page.getByLabelText(m.input_cost_per_token()).fill("11");
  await identifier.fill(model.name);
  await page.getByRole("button", { name: m.save(), exact: true }).click();
  expect(updateCompletion).toHaveBeenCalledExactlyOnceWith(
    { id: model.id },
    expect.objectContaining({
      name: model.name,
      input_cost_per_token: 0,
      output_cost_per_token: 0.0000075
    })
  );
});

it("lets an administrator explicitly clear a restored price", async () => {
  const identifier = await changeId();
  await identifier.fill(model.name);
  await page.getByLabelText(m.output_cost_per_token()).fill("");
  await page.getByRole("button", { name: m.save(), exact: true }).click();
  expect(updateCompletion).toHaveBeenCalledExactlyOnceWith(
    { id: model.id },
    expect.objectContaining({
      name: model.name,
      input_cost_per_token: 0,
      output_cost_per_token: null
    })
  );
});

it("keeps the existing vector size and input limit when looking up an embedding price", async () => {
  render(EditModelDialog, {
    model: {
      id: "em",
      name: "text-embedding-3-small",
      nickname: "Private",
      family: "openai",
      dimensions: 768,
      max_input: 2048,
      provider_type: "openai",
      is_deprecated: false,
      open_source: false
    },
    type: "embeddingModel",
    openController: writable(true)
  });
  await page.getByRole("button", { name: m.lookup_defaults() }).click();
  await expect.element(page.getByLabelText(m.input_cost_per_token())).toHaveValue(2);
  await page.getByRole("button", { name: m.save(), exact: true }).click();
  expect(updateCompletion).toHaveBeenCalledWith(
    { id: "em" },
    expect.objectContaining({ dimensions: 768, max_input: 2048, input_cost_per_token: 0.000002 })
  );
});

it("explains how to fix the region when saving an edited model", async () => {
  updateCompletion.mockRejectedValueOnce(
    new EneoError("blocked", "RESPONSE", 400, 9007, { code: "unsupported_bedrock_region" })
  );
  const field = await changeId();
  await field.fill("eusc-de-east-1/model");
  await page.getByRole("button", { name: m.save(), exact: true }).click();
  await expect.element(page.getByRole("alert")).toHaveTextContent(m.model_region_edit());
});
