import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, expect, it, vi } from "vitest";
import "../../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

const list = vi.hoisted(() => vi.fn());
vi.mock("$lib/core/Eneo", () => ({ getEneo: () => ({ apps: { runs: { list } } }) }));
const socket = vi.hoisted(() => ({ runChanged: (_: { app_id: string }) => {} }));
vi.mock("$lib/core/EneoSocket", () => ({
  getEneoSocket: () => ({
    subscribe: (_: string, listener: typeof socket.runChanged) => {
      socket.runChanged = listener;
      return () => {};
    }
  })
}));
vi.mock("./DashboardAppRunView.svelte", () => ({ default: () => {} }));

import AppPage from "./+page.svelte";

const run = (id: string) => ({
  id,
  input: { files: [], text: id },
  status: "queued",
  created_at: "2026-12-22T09:00:00Z"
});
const app = (id: string) => ({ data: { app: { id, name: id } } }) as never;
const links = () =>
  [...document.querySelectorAll<HTMLAnchorElement>("a[href*='/results/']")].map((link) =>
    link.getAttribute("href")?.replace(/^.*\/app\//, "")
  );
const openResults = () => page.getByRole("button", { name: m.results(), exact: true }).click();
const settled = () => new Promise((resolve) => setTimeout(resolve, 30));

beforeEach(() => {
  list.mockReset();
});

it("shows the results of the app that is open, whichever answer comes last", async () => {
  let answer!: (runs: unknown[]) => void;
  list.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  const { rerender } = render(AppPage, app("a1"));
  await openResults();
  await expect.element(page.getByText(m.no_previous_results_found())).not.toBeInTheDocument();

  list.mockResolvedValueOnce([run("two")]);
  await rerender(app("a2"));
  await vi.waitFor(() => expect(links()).toEqual(["a2/results/two"]));
  answer([run("one")]);
  await settled();

  expect(links()).toEqual(["a2/results/two"]);
});

it("loads the results again when they could not be loaded", async () => {
  list.mockRejectedValueOnce(new Error("offline"));
  const { container } = render(AppPage, app("a1"));
  await openResults();
  await expect.element(page.getByRole("alert")).toHaveTextContent(m.app_results_load_failed());
  await expectNoAxeViolations(container);
  list.mockResolvedValueOnce([run("one")]);

  (page.getByRole("button", { name: m.retry() }).element() as HTMLElement).focus();
  await userEvent.keyboard("{Enter}");

  await vi.waitFor(() => expect(links()).toEqual(["a1/results/one"]));
  await expect.element(page.getByRole("region", { name: m.results() })).toHaveFocus();
});

it("says when the results that it shows could not be read again", async () => {
  list.mockResolvedValueOnce([run("one")]);
  render(AppPage, app("a1"));
  await openResults();
  await vi.waitFor(() => expect(links()).toEqual(["a1/results/one"]));
  list.mockRejectedValueOnce(new Error("offline"));

  socket.runChanged({ app_id: "a1" });

  await expect.element(page.getByRole("alert")).toHaveTextContent(m.app_results_load_failed());
  expect(links()).toEqual(["a1/results/one"]);
});
