import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";
import { getResultTitle } from "$lib/features/apps/getResultTitle";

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
const api = vi.hoisted(() => ({
  list: vi.fn(),
  remove: vi.fn(),
  listeners: new Set<(update: { app_id: string }) => void>()
}));
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({ apps: { runs: { list: api.list, delete: api.remove } } })
}));
vi.mock("$lib/core/EneoSocket", () => ({
  getEneoSocket: () => ({
    subscribe: (_: string, listener: (update: { app_id: string }) => void) => {
      api.listeners.add(listener);
      return () => api.listeners.delete(listener);
    }
  })
}));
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

import AppPage from "./+page.svelte";

const runs = (...texts: string[]) =>
  texts.map((text) => ({
    id: `run-${text}`,
    input: { files: [], text },
    status: "complete",
    created_at: "2026-12-22T09:00:00Z"
  }));

const app = (id: string) => ({
  data: {
    currentSpace: { name: "Kansliet", personal: false },
    app: { id, name: id, permissions: ["read"] }
  }
});

/** The next time an app's results are asked for, they come when the test lets them. */
function holdResults() {
  let answer!: (runs: unknown[]) => void;
  let fail!: () => void;
  const results = new Promise<unknown[]>((resolve, reject) => {
    answer = resolve;
    fail = () => reject(new Error("offline"));
  });
  api.list.mockReturnValueOnce(results);
  return { answer, fail };
}

const tab = (name: string) => page.getByRole("tab", { name, exact: true });

async function openResults(id: string) {
  const view = render(AppPage, app(id) as never);
  view.container.style.cssText =
    "position: relative; z-index: 10; display: flex; height: 100dvh; width: 100%;";
  await tab(m.results()).click();
  return {
    container: view.container,
    switchTo: (next: string) => view.rerender(app(next) as never)
  };
}

/** Where the listed results lead. */
const links = () =>
  [...document.querySelectorAll<HTMLAnchorElement>("tbody a")].map((link) =>
    link.getAttribute("href")?.replace(/^.*\/apps\//, "")
  );
const settled = () => new Promise((resolve) => setTimeout(resolve, 30));
const runChanged = (app_id: string) => api.listeners.forEach((listener) => listener({ app_id }));

beforeEach(() => {
  api.list.mockReset().mockResolvedValue([]);
  api.remove.mockReset().mockResolvedValue(undefined);
  api.listeners.clear();
});

it("opens the form for a new run from the results", async () => {
  const { container } = await openResults("a1");
  const runForm = page.getByText("The run form");
  await expect.element(tab(m.results())).toHaveAttribute("aria-selected", "true");
  await expect.element(runForm).not.toBeVisible();

  await page.getByRole("button", { name: m.new_run(), exact: true }).click();

  await expect.element(tab(m.run())).toHaveAttribute("aria-selected", "true");
  await expect.element(runForm).toBeVisible();
  await expectNoAxeViolations(container);
});

describe("results of the app that is open", () => {
  it("are not replaced when those of the app before it come last", async () => {
    const first = holdResults();
    const { switchTo } = await openResults("a1");

    api.list.mockResolvedValueOnce(runs("two"));
    await switchTo("a2");
    await vi.waitFor(() => expect(links()).toEqual(["a2/results/run-two"]));
    first.answer(runs("one"));
    await settled();
    expect(links()).toEqual(["a2/results/run-two"]);

    const firstAgain = holdResults();
    await switchTo("a1");
    expect(links()).toEqual([]);
    firstAgain.answer(runs("one", "newer"));
    await vi.waitFor(() => expect(links()).toEqual(["a1/results/run-one", "a1/results/run-newer"]));
    expect(api.list.mock.calls).toEqual(["a1", "a2", "a1"].map((id) => [{ app: { id } }]));
  });

  it("are not replaced by an update of the app before it", async () => {
    api.list.mockResolvedValueOnce(runs("one"));
    const { switchTo } = await openResults("a1");
    await vi.waitFor(() => expect(links()).toEqual(["a1/results/run-one"]));
    const update = holdResults();
    runChanged("a1");

    api.list.mockResolvedValueOnce(runs("two"));
    await switchTo("a2");
    await vi.waitFor(() => expect(links()).toEqual(["a2/results/run-two"]));
    update.answer(runs("one", "newer"));
    await settled();
    expect(links()).toEqual(["a2/results/run-two"]);

    runChanged("a1");
    expect(api.list).toHaveBeenCalledTimes(3);
  });

  it.each([
    ["answer", (update: ReturnType<typeof holdResults>) => update.answer(runs("one"))],
    ["failure", (update: ReturnType<typeof holdResults>) => update.fail()]
  ])("are not held back by an update that hangs, nor replaced by its late %s", async (_, end) => {
    api.list.mockResolvedValueOnce(runs("one"));
    await openResults("a1");
    await vi.waitFor(() => expect(links()).toEqual(["a1/results/run-one"]));
    const update = holdResults();
    runChanged("a1");

    api.list.mockResolvedValueOnce(runs("one", "two"));
    runChanged("a1");
    await vi.waitFor(() => expect(links()).toEqual(["a1/results/run-one", "a1/results/run-two"]));
    end(update);
    await settled();

    expect(links()).toEqual(["a1/results/run-one", "a1/results/run-two"]);
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
  });

  it("say that they could not be read, also when an answer from before that comes after", async () => {
    const first = holdResults();
    await openResults("a1");
    api.list.mockRejectedValueOnce(new Error("offline"));
    runChanged("a1");
    await expect.element(page.getByRole("alert")).toHaveTextContent(m.app_results_load_failed());

    first.answer(runs("one"));
    await settled();

    await expect.element(page.getByRole("alert")).toHaveTextContent(m.app_results_load_failed());
  });

  it("stay when they could not be read again, and the page says so", async () => {
    api.list.mockResolvedValueOnce(runs("one"));
    const { container } = await openResults("a1");
    await vi.waitFor(() => expect(links()).toEqual(["a1/results/run-one"]));
    api.list.mockRejectedValueOnce(new Error("offline"));

    runChanged("a1");

    await expect.element(page.getByRole("alert")).toHaveTextContent(m.app_results_load_failed());
    expect(links()).toEqual(["a1/results/run-one"]);
    await expectNoAxeViolations(container);
    api.list.mockResolvedValueOnce(runs("one", "newer"));
    await page.getByRole("button", { name: m.retry() }).click();
    await vi.waitFor(() => expect(links()).toEqual(["a1/results/run-one", "a1/results/run-newer"]));
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
  });

  it("are not said to be none when the first one could not be read", async () => {
    await openResults("a1");
    await expect.element(page.getByText(m.no_previous_results_found())).toBeVisible();
    api.list.mockRejectedValueOnce(new Error("offline"));

    runChanged("a1");

    await expect.element(page.getByRole("alert")).toHaveTextContent(m.app_results_load_failed());
    await expect.element(page.getByText(m.no_previous_results_found())).not.toBeInTheDocument();
  });

  it("do not get a deleted run back from an answer from before that", async () => {
    api.list.mockResolvedValueOnce(runs("one", "two"));
    await openResults("a1");
    await vi.waitFor(() => expect(links()).toHaveLength(2));
    const update = holdResults();
    runChanged("a1");

    await page.getByRole("button", { name: m.actions() }).first().click();
    await page.getByRole("menuitem", { name: m.delete() }).click();
    await page.getByRole("button", { name: m.delete(), exact: true }).click();
    await vi.waitFor(() => expect(links()).toEqual(["a1/results/run-two"]));
    expect(api.remove).toHaveBeenCalledWith(expect.objectContaining({ id: "run-one" }));
    update.answer(runs("one", "two"));
    await settled();

    expect(links()).toEqual(["a1/results/run-two"]);
  });

  describe("when one is deleted and a new one comes first", () => {
    /** Opens the question whether to delete the first of the runs "one" and "two". */
    async function askToDeleteTheFirst() {
      api.list.mockResolvedValueOnce(runs("one", "two"));
      const { container } = await openResults("a1");
      await vi.waitFor(() => expect(links()).toHaveLength(2));
      await page.getByRole("button", { name: m.actions() }).first().click();
      await page.getByRole("menuitem", { name: m.delete() }).click();
      await expect.element(page.getByRole("alertdialog")).toHaveTextContent(title("one"));
      return container;
    }
    async function aNewRunComesFirst() {
      api.list.mockResolvedValueOnce(runs("newest", "one", "two"));
      runChanged("a1");
      await vi.waitFor(() => expect(links()).toHaveLength(3));
    }
    const title = (text: string) =>
      m.confirm_delete_result({ resultTitle: getResultTitle(runs(text)[0]) });
    const confirm = page.getByRole("alertdialog").getByRole("button", { name: m.delete() });

    it("before the answer to the question, the one that was asked about goes", async () => {
      await askToDeleteTheFirst();
      await aNewRunComesFirst();

      await expect.element(page.getByRole("alertdialog")).toHaveTextContent(title("one"));
      await confirm.click();

      await vi.waitFor(() =>
        expect(links()).toEqual(["a1/results/run-newest", "a1/results/run-two"])
      );
      expect(api.remove.mock.calls).toEqual([[expect.objectContaining({ id: "run-one" })]]);
    });

    it.each([
      ["still has it", ["newest", "one", "two"]],
      ["no longer has it", ["newest", "two"]]
    ])("while it is being deleted, the new one stays: the list %s", async (_, listed) => {
      let deleted!: () => void;
      api.remove.mockReturnValueOnce(new Promise<void>((resolve) => (deleted = resolve)));
      await askToDeleteTheFirst();
      await confirm.click();
      api.list.mockResolvedValueOnce(runs(...listed));
      runChanged("a1");
      await vi.waitFor(() => expect(links()).toEqual(listed.map((run) => `a1/results/run-${run}`)));

      deleted();
      await vi.waitFor(() =>
        expect(links()).toEqual(["a1/results/run-newest", "a1/results/run-two"])
      );
      await expect.element(page.getByRole("alertdialog")).not.toBeInTheDocument();
      api.list.mockResolvedValueOnce(runs("newest", "two"));
      runChanged("a1");
      await settled();

      expect(links()).toEqual(["a1/results/run-newest", "a1/results/run-two"]);
    });
  });

  describe("hand focus on when a run is deleted", () => {
    async function deleteTheFirst() {
      await page.getByRole("button", { name: m.actions() }).first().click();
      await page.getByRole("menuitem", { name: m.delete() }).click();
      await page.getByRole("button", { name: m.delete(), exact: true }).click();
    }
    const heading = page.getByRole("heading", { name: m.results() });

    it("to the one beside it, then to their heading", async () => {
      api.list.mockResolvedValueOnce(runs("one", "two"));
      await openResults("a1");
      await vi.waitFor(() => expect(links()).toHaveLength(2));

      await deleteTheFirst();
      await expect.element(page.getByRole("link", { name: /two/ })).toHaveFocus();

      await deleteTheFirst();
      await expect.element(page.getByText(m.no_previous_results_found())).toBeVisible();
      await expect.element(heading).toHaveFocus();
    });

    it("to their heading also when they could not be read again before that", async () => {
      api.list.mockResolvedValueOnce(runs("one"));
      await openResults("a1");
      await vi.waitFor(() => expect(links()).toHaveLength(1));
      api.list.mockRejectedValueOnce(new Error("offline"));
      runChanged("a1");
      await expect.element(page.getByRole("alert")).toBeVisible();

      await deleteTheFirst();

      await vi.waitFor(() => expect(links()).toEqual([]));
      await expect.element(heading).toHaveFocus();
      await userEvent.keyboard("{Tab}");
      await expect.element(page.getByRole("button", { name: m.retry() })).toHaveFocus();
    });
  });

  it("can be asked for again when they could not be loaded", async () => {
    const first = holdResults();
    const { container } = await openResults("a1");
    await expect.element(page.getByText(m.no_previous_results_found())).not.toBeInTheDocument();
    first.fail();

    await expect.element(page.getByRole("alert")).toHaveTextContent(m.app_results_load_failed());
    await expectNoAxeViolations(container);
    api.list.mockResolvedValueOnce(runs("one"));
    (page.getByRole("button", { name: m.retry() }).element() as HTMLElement).focus();
    await userEvent.keyboard("{Enter}");

    await vi.waitFor(() => expect(links()).toEqual(["a1/results/run-one"]));
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
    await expect.element(page.getByRole("tabpanel", { name: m.results() })).toHaveFocus();
  });
});
