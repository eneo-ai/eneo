import type { Eneo, ModelProviderPublic, OutboundHeaderOptions } from "@eneo/eneo-js";
import { page } from "vitest/browser";
import { writable } from "svelte/store";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import ProviderDialog from "./ProviderDialog.svelte";
import "../../../../app.css";

const originalEndpoint = "http://gateway.test/v1";
const newEndpoint = "https://other.test/v1";
const update = vi.fn<Eneo["modelProviders"]["update"]>();

vi.mock("$app/navigation", () => ({ invalidate: vi.fn() }));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({
    modelProviders: {
      update,
      getOutboundHeaderOptions: async (): Promise<OutboundHeaderOptions> => ({
        dynamic_values: [],
        supported_provider_types: ["hosted_vllm"],
        max_headers: 10
      }),
      getCapabilities: async () => ({
        providers: {
          hosted_vllm: {
            modes: ["completion"],
            models: {},
            fields: [
              { name: "api_key", required: false, secret: true, in: "credentials" },
              { name: "endpoint", required: true, secret: false, in: "config" }
            ]
          },
          openai: {
            modes: ["completion"],
            models: {},
            fields: [{ name: "api_key", required: true, secret: true, in: "credentials" }]
          }
        },
        default_fields: []
      })
    }
  })
}));

function renderDialog(maskedApiKey: string | null, providerType = "hosted_vllm") {
  const provider: ModelProviderPublic = {
    id: "provider-1",
    tenant_id: "tenant-1",
    name: "Gateway",
    provider_type: providerType,
    is_active: true,
    config: { endpoint: originalEndpoint },
    masked_api_key: maskedApiKey,
    outbound_headers: [],
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z"
  };
  update.mockResolvedValue(provider);
  render(ProviderDialog, { openController: writable(true), provider });
}

const apiKeyInput = () => page.getByLabelText(m.api_key(), { exact: true });
const endpointInput = () => page.getByLabelText(m.endpoint_url(), { exact: true });
const save = () => page.getByRole("button", { name: m.save_changes() }).click();
const sentPayload = async () => {
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1));
  return update.mock.calls[0][1];
};

describe("ProviderDialog API key", () => {
  beforeEach(() => update.mockClear());

  it("saves a key typed for a provider that has none", async () => {
    renderDialog(null);

    await apiKeyInput().fill("new-test-key");
    await save();

    expect((await sentPayload()).credentials).toEqual({ api_key: "new-test-key" });
  });

  it("saves without a key when the key is optional and none is stored", async () => {
    renderDialog(null);

    await save();

    expect((await sentPayload()).credentials).toBeUndefined();
  });

  it("refuses a blank key when the provider requires one", async () => {
    renderDialog(null, "openai");

    await apiKeyInput().fill("   ");
    await save();

    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.api_credentials_required_for_provider());
    expect(update).not.toHaveBeenCalled();
  });

  it("leaves a stored key alone when it is not being changed", async () => {
    renderDialog("...1234");

    await save();

    expect((await sentPayload()).credentials).toBeUndefined();
  });

  it("omits a pending key when restoring the original endpoint hides the input", async () => {
    renderDialog("...1234");
    await endpointInput().fill(newEndpoint);
    await apiKeyInput().fill("key-for-other-endpoint");

    await endpointInput().fill(originalEndpoint);
    await expect.element(page.getByText("...1234", { exact: true })).toBeVisible();
    await save();

    expect((await sentPayload()).credentials).toBeUndefined();
  });

  it("requires a non-blank replacement for a new endpoint even when the key is optional", async () => {
    renderDialog("...1234");
    await endpointInput().fill(newEndpoint);
    await expect.element(apiKeyInput()).toBeRequired();
    await apiKeyInput().fill("   ");
    await save();

    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.provider_endpoint_change_requires_key());
    expect(update).not.toHaveBeenCalled();

    await apiKeyInput().fill("  replacement-key  ");
    await save();
    expect(await sentPayload()).toMatchObject({
      config: { endpoint: newEndpoint },
      credentials: { api_key: "replacement-key" }
    });
  });

  it("keeps the stored key after cancelling a manual replacement", async () => {
    renderDialog("...1234");
    await page.getByRole("button", { name: m.change(), exact: true }).click();
    await apiKeyInput().fill("discard-this-key");
    await page.getByRole("button", { name: m.cancel_keep_current_key() }).click();
    await save();

    expect((await sentPayload()).credentials).toBeUndefined();
  });
});
