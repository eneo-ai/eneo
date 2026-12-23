import type { App } from "@eneo/eneo-js";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";

const mocks = vi.hoisted(() => ({ create: vi.fn(), goto: vi.fn() }));
vi.mock("$app/navigation", () => ({ goto: mocks.goto }));
vi.mock("$app/paths", () => ({ resolve: (path: string) => path }));
vi.mock("$app/state", () => ({
  page: {
    get data() {
      return { app: opened };
    }
  }
}));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({ apps: { runs: { create: mocks.create } } })
}));

import DashboardAppRunView from "../../../routes/(app)/dashboard/app/[appId]/DashboardAppRunView.svelte";

const app = (id: string) =>
  ({ id, name: id, input_fields: [{ type: "text-field" }], allowed_mimetypes: [] }) as never as App;
let opened = $state.raw(app("a1"));

/** Sends in a run of the first app, whose answer the test lets come. */
async function submit() {
  let answer!: (run: { id: string }) => void;
  mocks.create.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  const view = render(DashboardAppRunView);
  await page.getByRole("textbox").fill("Protokoll");
  await page.getByRole("button", { name: m.submit(), exact: true }).click();
  expect(mocks.create).toHaveBeenCalledWith(expect.objectContaining({ app: app("a1") }));
  return {
    ...view,
    created: async () => {
      answer({ id: "r1" });
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
  };
}

beforeEach(() => {
  opened = app("a1");
  mocks.goto.mockReset();
});

describe("a run that has been sent in", () => {
  it("opens when it has been created", async () => {
    const { created } = await submit();
    await created();
    expect(mocks.goto).toHaveBeenCalledExactlyOnceWith("/dashboard/app/a1/results/r1");
  });

  it("does not take the person away from another app they have opened meanwhile", async () => {
    const { created } = await submit();
    opened = app("a2");
    await created();
    expect(mocks.goto).not.toHaveBeenCalled();
  });

  it("does not take the person away from another page they have opened meanwhile", async () => {
    const { created, unmount } = await submit();
    unmount();
    await created();
    expect(mocks.goto).not.toHaveBeenCalled();
  });
});
