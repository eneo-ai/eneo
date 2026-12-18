import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, expect, it, vi } from "vitest";
import { tick } from "svelte";
import { invalidate } from "$app/navigation";
import { EneoError } from "@eneo/eneo-js";
import { writable } from "svelte/store";
import { m } from "$lib/paraglide/messages";
import AddWizard from "./AddWizard.svelte";
import "../../../../../app.css";

const listModels = vi.hoisted(() => vi.fn());
const lookup = vi.hoisted(() => vi.fn());
const createProvider = vi.hoisted(() => vi.fn(async () => ({ id: "created-provider" })));
const createCompletion = vi.hoisted(() =>
  vi.fn(async (_body: { name: string }) => ({ id: "created" }))
);
const validateModel = vi.hoisted(() =>
  vi.fn(
    async (
      _provider: { id: string },
      _body: { model_name: string },
      _signal: AbortSignal
    ): Promise<{ success: boolean; error?: string; code?: string }> => ({ success: true })
  )
);
vi.mock("$app/navigation", () => ({ invalidate: vi.fn(), goto: vi.fn() }));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({
    modelProviders: {
      create: createProvider,
      getModelDefaults: lookup,
      getCapabilities: async () => ({
        providers: {
          openai: {
            modes: ["completion"],
            models: { completion: [{ name: "shared" }] },
            fields: []
          }
        },
        default_fields: []
      }),
      getOutboundHeaderOptions: async () => ({
        dynamic_values: [],
        supported_provider_types: [],
        max_headers: 10
      }),
      listModels: async ({ id }: { id: string }) =>
        listModels() ?? [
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

afterEach(() => vi.resetAllMocks());

const button = (name: string) => page.getByRole("button", { name, exact: true });

async function openWizard(preSelectedProviderId: string | null) {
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
    preSelectedProviderId
  });
  await Promise.resolve();
  open.set(true);
  return open;
}

async function startWizard() {
  const open = await openWizard("first");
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
    { model_name: "shared", model_type: "completion" },
    expect.any(AbortSignal)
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

async function openProviderForm() {
  await page.getByRole("tab", { name: m.create_new_provider() }).click();
  await button("OpenAI").click();
}

async function startProviderCreation() {
  let complete!: (result: { id: string }) => void;
  createProvider.mockImplementationOnce(() => new Promise((resolve) => (complete = resolve)));
  const open = await openWizard(null);
  await openProviderForm();
  await button(m.create_and_continue()).click();
  await expect.element(button(m.creating())).toBeDisabled();
  return { open, complete };
}

it("keeps a queue at the selected provider when an earlier provider creation finishes", async () => {
  const { complete } = await startProviderCreation();
  await button(m.back()).click();
  await page.getByRole("tab", { name: m.use_existing_provider() }).click();
  await page.getByRole("button", { name: /Provider B/ }).click();
  await button("second-example").click();
  await button(m.add_another_model()).click();
  await expect.element(button(m.test_model())).toBeVisible();

  complete({ id: "created-provider" });
  await tick();
  await expect.element(button(m.finish())).toBeEnabled();
  await button(m.finish()).click();
  await vi.waitFor(() => expect(createCompletion).toHaveBeenCalledOnce());
  expect(createCompletion).toHaveBeenCalledWith(
    expect.objectContaining({
      provider_id: "second",
      display_name: "second-example",
      input_cost_per_token: 0.00000015
    })
  );
});

it("ignores a previous provider response while a new credentials form is open", async () => {
  const { open, complete } = await startProviderCreation();
  open.set(false);
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  open.set(true);
  await openProviderForm();
  await page.getByLabelText(m.provider_name()).fill("My second provider");

  complete({ id: "earlier-provider" });
  await tick();
  await button(m.create_and_continue()).click();
  await button("created-provider-example").click();
  await button(m.finish()).click();
  await vi.waitFor(() => expect(createCompletion).toHaveBeenCalledOnce());
  expect(createCompletion).toHaveBeenCalledWith(
    expect.objectContaining({ provider_id: "created-provider" })
  );
});

async function addManualDetails(id: string) {
  await page.getByPlaceholder(m.model_identifier_placeholder_completion()).fill(id);
  await page.getByLabelText(m.display_name(), { exact: true }).fill("Private " + id.trim());
  await page.getByPlaceholder(m.max_input_tokens()).fill("10000");
  await page.getByPlaceholder(m.max_output_tokens()).fill("2000");
}

async function queueModels() {
  const open = await openWizard("first");
  for (const id of ["A", "B", "C"]) {
    await addManualDetails(id);
    await button(m.add_another_model()).click();
  }
  return open;
}

it("finishes a confirmed batch even if Escape or the host requests dismissal during the first write", async () => {
  let complete!: (result: { id: string }) => void;
  createCompletion.mockImplementationOnce(() => new Promise((resolve) => (complete = resolve)));
  const open = await queueModels();
  await button(m.finish()).click();
  await vi.waitFor(() => expect(createCompletion).toHaveBeenCalledOnce());
  expect(validateModel).toHaveBeenCalledTimes(3);
  await userEvent.keyboard("{Escape}");
  const overlay = document.querySelector<HTMLElement>('[data-slot="dialog-overlay"]');
  if (!overlay) throw new Error("Missing dialog overlay");
  await userEvent.click(overlay, { position: { x: 2, y: 2 } });
  open.set(false);
  await expect.element(page.getByRole("dialog")).toBeVisible();
  complete({ id: "A" });
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["A", "B", "C"]);
});

it("keeps only a failed middle model for retry", async () => {
  createCompletion.mockResolvedValueOnce({ id: "A" }).mockRejectedValueOnce(new Error("B failed"));
  await queueModels();
  await button(m.finish()).click();
  await expect.element(button(m.finish())).toBeEnabled();
  expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["A", "B", "C"]);
  await button(m.finish()).click();
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["A", "B", "C", "B"]);
});

it.each(["Cancel", "Escape", "outside"])(
  "cancels validation with %s and keeps the queue despite a late answer",
  async (action) => {
    let first!: (result: { success: boolean }) => void;
    let second!: (result: { success: boolean }) => void;
    validateModel
      .mockImplementationOnce(() => new Promise((resolve) => (first = resolve)))
      .mockImplementationOnce(() => new Promise((resolve) => (second = resolve)));
    await queueModels();
    await button(m.finish()).click();
    if (action === "Cancel") await button(m.cancel()).click();
    else if (action === "Escape") await userEvent.keyboard("{Escape}");
    else {
      const overlay = document.querySelector<HTMLElement>('[data-slot="dialog-overlay"]');
      if (!overlay) throw new Error("Missing dialog overlay");
      await userEvent.click(overlay, { position: { x: 2, y: 2 } });
    }
    await expect.poll(() => validateModel.mock.calls[0]?.[2].aborted).toBe(true);
    await button(m.finish()).click();
    first({ success: true });
    await tick();
    await expect.element(button(m.validating_models())).toBeDisabled();
    expect(createCompletion).not.toHaveBeenCalled();
    second({ success: true });
    await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
    expect(validateModel.mock.calls.map(([, body]) => body.model_name)).toEqual([
      "A",
      "A",
      "B",
      "C"
    ]);
    expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["A", "B", "C"]);
  }
);

it("names the model whose validation request failed and cannot override it", async () => {
  validateModel.mockRejectedValueOnce(
    new EneoError("Invalid region", "RESPONSE", 400, 9007, { code: "unsupported_bedrock_region" })
  );
  await queueModels();
  await button(m.finish()).click();
  await expect.element(page.getByText(m.model_validation_blocked())).toBeVisible();
  await expect.element(page.getByText("A: " + m.model_region_edit())).toBeVisible();
  await expect.element(button(m.create_anyway())).not.toBeInTheDocument();
  expect(createCompletion).not.toHaveBeenCalled();
});

it("restores unsaved prices only for the matching ID after a typo", async () => {
  await startWizard();
  const id = page.getByPlaceholder(m.model_identifier_placeholder_completion());
  const price = page.getByLabelText(m.input_cost_per_token());
  await addManualDetails("private-type");
  await price.fill("7.5");
  await id.fill("private-typo");
  await expect.element(price).toHaveValue(null);
  await price.fill("0");
  await id.fill("private-type");
  await button(m.finish()).click();
  await vi.waitFor(() => expect(createCompletion).toHaveBeenCalledOnce());
  expect(createCompletion).toHaveBeenCalledWith(
    expect.objectContaining({ name: "private-type", input_cost_per_token: 0.0000075 })
  );
});

it("closes immediately on Cancel and a slow reload cannot close the next session", async () => {
  const open = await queueModels();
  let resolve!: () => void;
  const reload = new Promise<void>((done) => (resolve = done));
  vi.mocked(invalidate).mockReturnValue(reload);
  await button(m.cancel()).click();
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  expect(invalidate).toHaveBeenCalledWith("admin:models:load");
  expect(createCompletion).not.toHaveBeenCalled();
  open.set(true);
  await button("first-example").click();
  resolve();
  await tick();
  await expect.element(button(m.finish())).toBeEnabled();
  await button(m.finish()).click();
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["shared"]);
});

it("does not submit a successful draft twice if defaults arrive during a partial write", async () => {
  let finishLookup!: (value: object) => void;
  let rejectFirst!: (error: Error) => void;
  lookup.mockImplementationOnce(() => new Promise((resolve) => (finishLookup = resolve)));
  createCompletion.mockImplementationOnce(() => new Promise((_, reject) => (rejectFirst = reject)));
  await openWizard("first");
  for (const name of ["A", "P"]) {
    await addManualDetails(name);
    if (name === "A") await button(m.add_another_model()).click();
  }
  await button(m.lookup_defaults()).click();
  await button(m.finish()).click();
  await vi.waitFor(() => expect(createCompletion).toHaveBeenCalledOnce());
  finishLookup({
    found: true,
    mode: "completion",
    max_input_tokens: 31000,
    max_output_tokens: 7000
  });
  await tick();
  rejectFirst(new Error("failure"));
  await expect.element(button(m.finish())).toBeEnabled();
  await button(m.finish()).click();
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["A", "P", "A"]);
});

it("shows a partial failure by name and refreshes the created models on Escape", async () => {
  createCompletion
    .mockResolvedValueOnce({ id: "A" })
    .mockRejectedValueOnce(
      new EneoError("refused", "RESPONSE", 400, 9007, { code: "unsupported_bedrock_region" })
    );
  await queueModels();
  await button(m.finish()).click();
  await expect.element(page.getByRole("alert")).toHaveTextContent("B: " + m.model_region_edit());
  expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["A", "B", "C"]);
  await userEvent.keyboard("{Escape}");
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  expect(invalidate).toHaveBeenCalledWith("admin:models:load");
});

it("asks for a model ID before accepting prices and preserves zero after clearing and retyping it", async () => {
  await openWizard("first");
  const price = page.getByLabelText(m.input_cost_per_token());
  const id = page.getByPlaceholder(m.model_identifier_placeholder_completion());
  await expect.element(price).toBeDisabled();
  await id.fill("private");
  await price.fill("0");
  await id.fill("");
  await expect.element(price).toBeDisabled();
  await id.fill("private");
  await expect.element(price).toHaveValue(0);
});

it.each(["", "0", "8"])(
  "keeps an edited catalog price of %j after reselecting and switching back",
  async (price) => {
    listModels.mockReturnValueOnce([
      {
        name: "shared",
        display_name: "first-example",
        mode: "completion",
        max_input_tokens: 10000,
        max_output_tokens: 2000,
        input_cost_per_token: 0.0000025
      },
      {
        name: "other",
        display_name: "second-example",
        mode: "completion",
        max_input_tokens: 6000,
        max_output_tokens: 3000,
        input_cost_per_token: 0.000004
      }
    ]);
    await startWizard();
    const field = page.getByLabelText(m.input_cost_per_token());
    const expected = price === "" ? null : Number(price);
    await field.fill(price);
    await button("first-example").click();
    await expect.element(field).toHaveValue(expected);
    await button("second-example").click();
    await expect.element(field).toHaveValue(4);
    await button("first-example").click();
    await button(m.finish()).click();
    await vi.waitFor(() =>
      expect(createCompletion).toHaveBeenCalledWith(
        expect.objectContaining({
          name: "shared",
          input_cost_per_token: expected == null ? null : expected / 1_000_000
        })
      )
    );
  }
);

it.each(["", "0", "7.5"])(
  "keeps edits made after requesting defaults (price %j)",
  async (price) => {
    let finish!: (value: object) => void;
    lookup.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        })
    );
    await startWizard();
    const refresh = button(m.lookup_defaults());
    await refresh.click();
    await page.getByLabelText(m.input_cost_per_token()).fill(price);
    await page.getByPlaceholder(m.max_input_tokens()).fill("16000");
    finish({
      found: true,
      mode: "completion",
      input_cost_per_token: 0.000003,
      max_input_tokens: 15000,
      max_output_tokens: 5000
    });
    await expect.element(refresh).toBeEnabled();
    await button(m.finish()).click();
    await vi.waitFor(() =>
      expect(createCompletion).toHaveBeenCalledWith(
        expect.objectContaining({
          input_cost_per_token: price === "" ? null : Number(price) / 1_000_000,
          max_input_tokens: 16000
        })
      )
    );
  }
);

it("validates and saves the same trimmed ID for queued and unqueued models", async () => {
  await startWizard();
  const field = page.getByPlaceholder(m.model_identifier_placeholder_completion());
  await field.fill("  shared  ");
  await button(m.add_another_model()).click();
  await addManualDetails("  other  ");
  await button(m.finish()).click();
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  expect(validateModel.mock.calls.map(([, body]) => body.model_name)).toEqual(["shared", "other"]);
  expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["shared", "other"]);
});

it("lets the administrator finish an incomplete draft before saving the queue", async () => {
  await startWizard();
  await button(m.add_another_model()).click();
  const id = page.getByPlaceholder(m.model_identifier_placeholder_completion());
  await id.fill("unfinished");
  await button(m.finish()).click();
  const warning = page.getByRole("alertdialog");
  await expect.element(warning).toHaveTextContent(m.discard_unfinished_model_description());
  expect(validateModel).not.toHaveBeenCalled();
  await warning.getByRole("button", { name: m.cancel() }).click();
  await expect.element(id).toHaveValue("unfinished");
  await addManualDetails("unfinished");
  await button(m.finish()).click();
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["shared", "unfinished"]);
});

it("only saves the queue once the administrator discards a partial draft without an ID", async () => {
  await startWizard();
  await button(m.add_another_model()).click();
  await page.getByPlaceholder(m.max_input_tokens()).fill("16000");
  await button(m.finish()).click();
  const warning = page.getByRole("alertdialog");
  await expect.element(warning).toBeVisible();
  expect(validateModel).not.toHaveBeenCalled();
  await warning.getByRole("button", { name: m.discard_changes() }).click();
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  expect(createCompletion.mock.calls.map(([body]) => body.name)).toEqual(["shared"]);
});

it("localizes a listing error and keeps the bundled catalog available", async () => {
  listModels.mockReturnValueOnce([
    { error: "The endpoint was not found", code: "provider_model_list_not_found" }
  ]);
  await openWizard("first");
  await expect.element(page.getByText(m.provider_model_list_not_found())).toBeVisible();
  await expect.element(button("shared")).toBeVisible();
});
