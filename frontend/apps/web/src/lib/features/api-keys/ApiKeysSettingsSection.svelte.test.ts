import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import "../../../app.css";
import { EneoError } from "@eneo/eneo-js";
import { m } from "$lib/paraglide/messages";

const list = vi.hoisted(() => vi.fn());
vi.mock("$lib/core/Eneo", () => ({ getEneo: () => ({ apiKeys: { list } }) }));
vi.mock("$lib/core/AppContext", () => ({
  getAppContext: () => ({ user: { id: "u1", hasPermission: () => false }, tenant: { id: "t1" } })
}));
vi.mock("./notificationPreferences", async (original) => ({
  ...(await original<object>()),
  listNotificationSubscriptions: async () => []
}));
vi.mock("./expiringKeysStore", () => ({ getExpiringKeysStore: () => ({}) }));

import ApiKeysSettingsSection from "./ApiKeysSettingsSection.svelte";

it("does not say that there are no keys when they could not be loaded", async () => {
  // What a proxy answers while the backend is away has no text for a person.
  list.mockRejectedValue(new EneoError("Failed to fetch", "CONNECTION", 0, 0));

  render(ApiKeysSettingsSection, { scopeType: "space", scopeId: "s1", scopeName: "Kansliet" });

  await expect.element(page.getByText(m.api_keys_load_error())).toBeVisible();
  await expect.element(page.getByText(m.api_keys_empty_space())).not.toBeInTheDocument();
});
