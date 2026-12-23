import type { App } from "@eneo/eneo-js";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../../app.css";
import { m } from "$lib/paraglide/messages";

const mocks = vi.hoisted(() => ({ create: vi.fn(), goto: vi.fn() }));
vi.mock("$app/navigation", () => ({
  goto: mocks.goto,
  afterNavigate: vi.fn(),
  beforeNavigate: vi.fn(),
  replaceState: vi.fn()
}));
vi.mock("$app/paths", () => ({ resolve: (path: string) => path }));
vi.mock("$app/state", () => ({
  page: {
    url: new URL("https://eneo.test/"),
    state: {},
    get data() {
      return { app: opened };
    }
  }
}));
vi.mock("$app/stores", async () => {
  const { readable } = await import("svelte/store");
  return { page: readable({ url: new URL("https://eneo.test/"), state: {} }) };
});
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({ apps: { runs: { create: mocks.create, list: async () => [] } } })
}));
vi.mock("$lib/core/EneoSocket", () => ({ getEneoSocket: () => ({ subscribe: () => () => {} }) }));
vi.mock("$lib/features/spaces/SpacesManager", async () => {
  const { readable } = await import("svelte/store");
  const currentSpace = { routeId: "s1", name: "Kansliet", applications: { apps: [] } };
  return { getSpacesManager: () => ({ state: { currentSpace: readable(currentSpace) } }) };
});
vi.mock("$lib/features/apps/components/AppSwitcher.svelte", () => ({ default: () => {} }));

import DashboardPage from "../../../routes/(app)/dashboard/app/[appId]/+page.svelte";
import SpacePage from "../../../routes/(app)/spaces/[spaceId]/apps/[appId]/+page.svelte";

const app = (id: string) =>
  ({ id, name: id, input_fields: [{ type: "text-field" }], allowed_mimetypes: [] }) as never as App;
let opened = $state.raw(app("a1"));

const field = () => page.getByRole("textbox");
const button = (name: string) => page.getByRole("button", { name, exact: true });

/** Opens the first app and sends in a run, whose answer the test lets come. */
async function submit(AppPage: typeof SpacePage | typeof DashboardPage) {
  let answer!: (run: { id: string }) => void;
  mocks.create.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  const props = () =>
    ({ data: { currentSpace: { name: "Kansliet", personal: false }, app: opened } }) as never;
  const view = render(AppPage as typeof SpacePage, props());
  view.container.style.cssText =
    "position: relative; z-index: 10; display: flex; height: 100dvh; width: 100%;";
  await field().fill("Protokoll");
  await button(m.submit()).click();
  expect(mocks.create).toHaveBeenCalledWith(expect.objectContaining({ app: app("a1") }));
  return {
    unmount: view.unmount,
    switchTo: async (id: string) => {
      opened = app(id);
      await view.rerender(props());
    },
    created: async () => {
      answer({ id: "r1" });
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
  };
}

beforeEach(() => {
  opened = app("a1");
  mocks.create.mockReset();
  mocks.goto.mockReset();
});

describe.each([
  ["a space", SpacePage, "/spaces/s1/apps/a1/results/r1"],
  ["the dashboard", DashboardPage, "/dashboard/app/a1/results/r1"]
])("a run that has been sent in from %s", (_, AppPage, result) => {
  it("opens when it has been created", async () => {
    const { created } = await submit(AppPage);
    await created();
    expect(mocks.goto).toHaveBeenCalledExactlyOnceWith(result);
  });

  it("leaves another app that has been opened meanwhile alone", async () => {
    const { created, switchTo } = await submit(AppPage);
    await switchTo("a2");
    // What is entered for one app is not sent to another.
    await expect.element(field()).toHaveValue("");
    await field().fill("Avtal");
    await expect.element(button(m.submit())).toBeEnabled();

    await created();
    await expect.element(field()).toHaveValue("Avtal");
    expect(mocks.goto).not.toHaveBeenCalled();
  });

  it("does not take the person away from another page they have opened meanwhile", async () => {
    const { created, unmount } = await submit(AppPage);
    unmount();
    await created();
    expect(mocks.goto).not.toHaveBeenCalled();
  });
});
