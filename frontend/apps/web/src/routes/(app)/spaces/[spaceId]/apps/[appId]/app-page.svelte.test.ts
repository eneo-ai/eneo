import { page } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import "../../../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

vi.mock("$app/navigation", () => ({
  goto: vi.fn(),
  afterNavigate: vi.fn(),
  beforeNavigate: vi.fn(),
  replaceState: vi.fn()
}));
vi.mock("$app/state", () => ({
  page: { url: new URL("https://eneo.test/spaces/s1/apps/a1"), state: {} }
}));
vi.mock("$app/stores", async () => {
  const { readable } = await import("svelte/store");
  return { page: readable({ url: new URL("https://eneo.test/spaces/s1/apps/a1"), state: {} }) };
});
vi.mock("$lib/core/EneoSocket", () => ({ getEneoSocket: () => ({ subscribe: () => () => {} }) }));
vi.mock("$lib/features/spaces/SpacesManager", async () => {
  const { readable } = await import("svelte/store");
  const currentSpace = { routeId: "s1", name: "Kansliet", applications: { apps: [] } };
  return { getSpacesManager: () => ({ state: { currentSpace: readable(currentSpace) } }) };
});
vi.mock("$lib/features/apps/components/AppSwitcher.svelte", () => ({ default: () => {} }));
vi.mock("./run/AppRunView.svelte", async () => {
  const { createRawSnippet } = await import("svelte");
  return { default: createRawSnippet(() => ({ render: () => "<p>The run form</p>" })) };
});
vi.mock("./results/AppResultsTable.svelte", () => ({ default: () => {} }));

import AppPage from "./+page.svelte";

it("opens the form for a new run from the results", async () => {
  const { container } = render(AppPage, {
    data: {
      currentSpace: { name: "Kansliet", personal: false },
      app: { id: "a1", name: "Sammanfatta", permissions: ["read"] },
      results: []
    }
  } as never);
  container.style.cssText =
    "position: relative; z-index: 10; display: flex; height: 100dvh; width: 100%;";
  const tab = (name: string) => page.getByRole("tab", { name, exact: true });

  const runForm = page.getByText("The run form");
  await expect.element(runForm).toBeVisible();

  await tab(m.results()).click();
  await expect.element(tab(m.results())).toHaveAttribute("aria-selected", "true");
  await expect.element(runForm).not.toBeVisible();

  await page.getByRole("button", { name: m.new_run(), exact: true }).click();

  await expect.element(tab(m.run())).toHaveAttribute("aria-selected", "true");
  await expect.element(runForm).toBeVisible();
  await expectNoAxeViolations(container);
});
