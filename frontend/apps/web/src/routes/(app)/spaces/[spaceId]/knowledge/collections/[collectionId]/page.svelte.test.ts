import { readable } from "svelte/store";
import { describe, expect, test, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import CollectionPage from "./+page.svelte";

vi.mock("$app/state", () => ({
  page: { url: new URL("http://localhost/spaces/s1/knowledge/collections/c1"), state: {} }
}));
vi.mock("$lib/features/spaces/SpacesManager", () => ({
  getSpacesManager: () => ({
    state: { currentSpace: readable({ routeId: "s1", embedding_models: [{ id: "m1" }] }) }
  })
}));
vi.mock("$lib/paraglide/messages", () => ({
  m: new Proxy<Record<string, () => string>>({}, { get: (_target, key) => () => String(key) })
}));
vi.mock("./BlobCreate.svelte", () => ({ default: vi.fn() }));
vi.mock("./BlobUpload.svelte", () => ({ default: vi.fn() }));
vi.mock("./BlobTable.svelte", () => ({ default: vi.fn() }));

describe("collection widget notices", () => {
  test.each([
    ["active", "widget_specialist_collection_notice"],
    ["unavailable", "widget_link_unavailable"],
    ["unknown", "widget_link_unknown"]
  ])("keeps the publication warning when the current route is %s", async (exposure, notice) => {
    render(CollectionPage, {
      data: {
        currentSpace: { id: "s1", name: "Library" },
        readonly: false,
        blobs: [],
        collection: {
          name: "Fees",
          embedding_model: { id: "m1" },
          widget_exposure: exposure,
          serves_active_widget: exposure === "active",
          exposed_on_publication: true
        }
      }
    });
    await expect.element(page.getByText(notice)).toBeVisible();
    await expect
      .element(page.getByText("widget_specialist_collection_on_publication"))
      .toBeVisible();
  });
});
