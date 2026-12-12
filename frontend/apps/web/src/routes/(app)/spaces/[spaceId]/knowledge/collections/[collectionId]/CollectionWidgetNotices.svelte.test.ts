import { describe, expect, test, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import CollectionWidgetNotices from "./CollectionWidgetNotices.svelte";

vi.mock("$lib/paraglide/messages", () => ({
  m: new Proxy<Record<string, () => string>>({}, { get: (_target, key) => () => String(key) })
}));

describe("collection widget notices", () => {
  test.each([
    ["active", "widget_specialist_collection_notice"],
    ["unavailable", "widget_link_unavailable"],
    ["unknown", "widget_link_unknown"]
  ] as const)(
    "keeps the publication warning when the current route is %s",
    async (exposure, notice) => {
      render(CollectionWidgetNotices, {
        collection: {
          widget_exposure: exposure,
          serves_active_widget: exposure === "active",
          exposed_on_publication: true
        }
      });
      await expect.element(page.getByText(notice)).toBeVisible();
      await expect
        .element(page.getByText("widget_specialist_collection_on_publication"))
        .toBeVisible();
    }
  );

  test("publishing the remaining draft clears only the publication warning", async () => {
    const active = { widget_exposure: "active", serves_active_widget: true } as const;
    const screen = render(CollectionWidgetNotices, {
      collection: { ...active, exposed_on_publication: true }
    });
    const warning = page.getByText("widget_specialist_collection_on_publication");
    await expect.element(warning).toBeVisible();

    await screen.rerender({ collection: { ...active, exposed_on_publication: false } });

    await expect.element(warning).not.toBeInTheDocument();
    await expect.element(page.getByText("widget_specialist_collection_notice")).toBeVisible();
  });
});
