import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, expect, it, vi } from "vitest";
import { writable } from "svelte/store";
import { m } from "$lib/paraglide/messages";
import AddWizard from "./AddWizard.svelte";
import "../../../../../app.css";

const createCompletion = vi.hoisted(() => vi.fn(async () => ({ id: "created" })));
const validateModel = vi.hoisted(() =>
  vi.fn(async (): Promise<{ success: boolean; error?: string }> => ({ success: true }))
);
vi.mock("$app/navigation", () => ({ invalidate: vi.fn(), goto: vi.fn() }));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({
    modelProviders: {
      getCapabilities: async () => ({ providers: {}, default_fields: [] }),
      listModels: async ({ id }: { id: string }) => [
        {
          name: "shared",
          display_name: id + "-example",
          mode: "completion",
          max_input_tokens: 10000,
          max_output_tokens: 2000,
          input_cost_per_token: id === "first" ? 0.0000025 : 0.00000015
        }
      ],
      validateModel
    },
    tenantModels: { createCompletion }
  })
}));
vi.mock("$lib/features/security-classifications/SecurityContext", () => ({
  getSecurityContext: () => ({ security_classifications: [] })
}));

afterEach(() => vi.clearAllMocks());

const button = (name: string) => page.getByRole("button", { name, exact: true });

async function startWizard() {
  const providers = ["first", "second"].map((id, index) => ({
    id,
    name: index === 0 ? "Provider A" : "Provider B",
    provider_type: "openai",
    is_active: true,
    config: {},
    tenant_id: "tenant",
    created_at: "2026-01-01",
    updated_at: "2026-01-01"
  }));
  const open = writable(false);
  render(AddWizard, {
    providers,
    openController: open,
    modelType: "completion",
    preSelectedProviderId: "first"
  });
  await Promise.resolve();
  open.set(true);
  await button("first-example").click();
  return open;
}

it("only submits the new provider's rates after discarding a queue with the same model ID", async () => {
  await startWizard();
  await button(m.add_another_model()).click();
  await expect.element(button(m.test_model())).toBeInTheDocument();
  await button(m.back()).click();
  await page.getByRole("button", { name: /Provider B/ }).click();
  await expect
    .element(page.getByRole("alertdialog"))
    .toHaveTextContent(m.discard_provider_models());
  await button(m.discard_changes()).click();
  await expect.element(button("second-example")).toBeVisible();
  await expect.element(button(m.finish())).toBeDisabled();
  await button("second-example").click();
  await button(m.finish()).click();
  await vi.waitFor(() => expect(createCompletion).toHaveBeenCalledOnce());
  expect(validateModel).toHaveBeenCalledExactlyOnceWith(
    { id: "second" },
    { model_name: "shared", model_type: "completion" }
  );
  expect(createCompletion).toHaveBeenCalledWith(
    expect.objectContaining({
      name: "shared",
      provider_id: "second",
      display_name: "second-example",
      input_cost_per_token: 0.00000015
    })
  );
});

it("keeps the original queue when the switch is cancelled", async () => {
  await startWizard();
  await button(m.add_another_model()).click();
  await button(m.back()).click();
  await page.getByRole("button", { name: /Provider B/ }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: m.cancel() }).click();
  await page.getByRole("button", { name: /Provider A/ }).click();
  await button(m.finish()).click();
  await vi.waitFor(() => expect(createCompletion).toHaveBeenCalledOnce());
  expect(createCompletion).toHaveBeenCalledWith(
    expect.objectContaining({
      provider_id: "first",
      display_name: "first-example",
      input_cost_per_token: 0.0000025
    })
  );
});

it("keeps an unqueued draft on returning from validation and clears it on a provider change", async () => {
  validateModel.mockResolvedValueOnce({ success: false, error: "test warning" });
  await startWizard();
  await button(m.finish()).click();
  await expect.element(page.getByText(/test warning/)).toBeVisible();
  await button(m.back()).click();
  await expect.element(button(m.finish())).toBeEnabled();
  await button(m.back()).click();
  await page.getByRole("button", { name: /Provider B/ }).click();
  await button(m.discard_changes()).click();
  await expect.element(button("second-example")).toBeVisible();
  await expect.element(button(m.finish())).toBeDisabled();
  expect(createCompletion).not.toHaveBeenCalled();
});

it("creates only the reviewed batch at the original provider", async () => {
  validateModel.mockResolvedValueOnce({ success: false, error: "test warning" });
  await startWizard();
  await expect
    .element(page.getByRole("button", { name: new RegExp(m.wizard_step_credentials()) }))
    .toBeDisabled();
  await button(m.finish()).click();
  await button(m.create_anyway()).click();
  await vi.waitFor(() => expect(createCompletion).toHaveBeenCalledOnce());
  expect(validateModel).toHaveBeenCalledOnce();
  expect(createCompletion).toHaveBeenCalledWith(
    expect.objectContaining({ provider_id: "first", name: "shared" })
  );
});

it("ignores validation from the previous opening of the wizard", async () => {
  let answer!: (result: { success: boolean }) => void;
  validateModel.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
  const open = await startWizard();
  await button(m.finish()).click();
  await expect.element(button(m.validating_models())).toBeDisabled();
  open.set(false);
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  open.set(true);
  await expect.element(button("first-example")).toBeVisible();
  answer({ success: true });
  await expect.element(button(m.finish())).toBeDisabled();
  expect(createCompletion).not.toHaveBeenCalled();
});
