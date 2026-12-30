import type { ModelProviderPublic } from "@eneo/eneo-js";
import { page } from "vitest/browser";
import { writable } from "svelte/store";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import ProviderDialog from "./ProviderDialog.svelte";
import "../../../../app.css";

const update = vi.fn(async () => ({}));

vi.mock("$app/navigation", () => ({ invalidate: vi.fn() }));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({
    modelProviders: {
      update,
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
  const provider = {
    id: "provider-1",
    name: "Gateway",
    provider_type: providerType,
    is_active: true,
    config: { endpoint: "http://gateway.test/v1" },
    masked_api_key: maskedApiKey,
    outbound_headers: []
  } as unknown as ModelProviderPublic;
  render(ProviderDialog, { openController: writable(true), provider });
}

const apiKeyInput = () => page.getByLabelText(m.api_key(), { exact: true });
const save = () => page.getByRole("button", { name: m.save_changes() }).click();
const sentPayload = async () => {
  await vi.waitFor(() => expect(update).toHaveBeenCalled());
  return (update.mock.lastCall as unknown[])[1] as { credentials?: Record<string, string> };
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

    await expect.element(page.getByText(m.api_credentials_required_for_provider())).toBeVisible();
    expect(update).not.toHaveBeenCalled();
  });

  it("leaves a stored key alone when it is not being changed", async () => {
    renderDialog("...1234");

    await save();

    expect((await sentPayload()).credentials).toBeUndefined();
  });
});
