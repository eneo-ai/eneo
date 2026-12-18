import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import ModelDraftForm from "./ModelDraftForm.svelte";
import { createEmptyDraft } from "./draft";
import "../../../../../../app.css";

const defaults = vi.hoisted(() => vi.fn());
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({ modelProviders: { getModelDefaults: defaults } })
}));
vi.mock("$lib/features/security-classifications/SecurityContext", () => ({
  getSecurityContext: () => ({ security_classifications: [] })
}));

it("ignores a delayed price and limits after the user edits the model id", async () => {
  let finish!: () => void;
  defaults.mockImplementationOnce(async () => {
    await new Promise<void>((resolve) => {
      finish = resolve;
    });
    return { found: true, input_cost_per_token: 0.00001, max_input_tokens: 16384 };
  });
  const draft = $state({
    ...createEmptyDraft("completion", "openai"),
    name: "original",
    inputCostPerTokenStr: "5",
    maxInputTokensStr: "4096"
  });
  render(ModelDraftForm, { draft, providerType: "openai", modelType: "completion" });
  const lookup = page.getByRole("button", { name: m.lookup_defaults() });
  await lookup.click();
  await page.getByRole("textbox", { name: new RegExp(m.model_identifier()) }).fill("other");
  finish();
  await expect.element(lookup).toBeEnabled();
  await expect.element(document.getElementById("input-cost")).toHaveValue(null);
  await expect.element(document.getElementById("max-input-tokens")).toHaveValue(4096);
});

it("applies returned prices and limits when the administrator makes no edits", async () => {
  defaults.mockResolvedValueOnce({
    found: true,
    mode: "completion",
    max_input_tokens: 15000,
    max_output_tokens: 5000,
    input_cost_per_token: 0.000003
  });
  const draft = $state({
    ...createEmptyDraft("completion", "openai"),
    name: "same",
    inputCostPerTokenStr: "8"
  });
  render(ModelDraftForm, { draft, providerType: "openai", modelType: "completion" });
  await page.getByRole("button", { name: m.lookup_defaults() }).click();
  await expect.element(document.getElementById("input-cost")).toHaveValue(3);
  await expect.element(document.getElementById("max-input-tokens")).toHaveValue(15000);
  await expect.element(document.getElementById("max-output-tokens")).toHaveValue(5000);
});

it("fills the embedding dimension and preserves an explicit zero price", async () => {
  defaults.mockResolvedValueOnce({
    found: true,
    mode: "embedding",
    output_vector_size: 384,
    input_cost_per_token: 0
  });
  const draft = $state({ ...createEmptyDraft("embedding", "openai"), name: "vector-model" });
  render(ModelDraftForm, { draft, providerType: "openai", modelType: "embedding" });
  await page.getByRole("button", { name: m.lookup_defaults() }).click();
  await expect.element(document.getElementById("dimensions")).toHaveValue(384);
  await expect.element(document.getElementById("input-cost")).toHaveValue(0);
});
