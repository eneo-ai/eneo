// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { recordAnnouncements, renderInApp, testAppContext } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { setRoute } from "@/test/navigation";
import type { Space } from "@/features/spaces/space";
import {
  makeCollection,
  makeIntegration,
  makeSpace,
  makeWebsite
} from "@/features/spaces/testing/space-fixture";

const state = vi.hoisted(() => ({
  space: null as unknown,
  posted: [] as { path: string; body: unknown }[],
  deleted: [] as string[],
  bulkResult: { total: 0, queued: 0, failed: 0, crawl_runs: [], errors: [] } as unknown,
  progress: [] as unknown[],
  progressPolls: 0,
  toasts: [] as { kind: string; message: string; description?: string }[]
}));

vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/spaces/use-space", async () => {
  const { useSpaceFromQuery } = await import("@/features/spaces/testing/space-query");
  return { useSpace: () => useSpaceFromQuery(() => state.space as Space) };
});
vi.mock("@/lib/api/browser", () => ({
  browserApi: {
    GET: (path: string) => {
      if (path === "/api/v1/spaces/{id}/knowledge/integrations/sync-progress/") {
        state.progressPolls += 1;
      }
      return Promise.resolve({
        data:
          path === "/api/v1/spaces/{id}/"
            ? state.space
            : path === "/api/v1/spaces/{id}/knowledge/integrations/sync-progress/"
              ? { items: state.progress }
              : { items: [] },
        response: new Response("{}")
      });
    },
    POST: (path: string, { body }: { body: unknown }) => {
      state.posted.push({ path, body });
      return Promise.resolve({ data: state.bulkResult, response: new Response("{}") });
    },
    DELETE: (path: string, { params }: { params: { path: { id: string } } }) => {
      state.deleted.push(`${path} ${params.path.id}`);
      return Promise.resolve({ data: null, response: new Response(null, { status: 204 }) });
    }
  }
}));
vi.mock("sonner", () => ({
  toast: {
    success: (message: string) => state.toasts.push({ kind: "success", message }),
    info: (message: string) => state.toasts.push({ kind: "info", message }),
    error: (message: string, options?: { description?: string }) =>
      state.toasts.push({ kind: "error", message, description: options?.description })
  }
}));
vi.mock("@/features/jobs/use-jobs", () => ({
  useJobs: () => ({ trackJob: () => {}, queueUploads: () => {} })
}));

import { KnowledgePage } from "./knowledge-page";

afterEach(() => {
  cleanup();
  // Astryx keeps one live region on <body>: no announcement may carry over.
  document.querySelectorAll("[data-astryx-live-region]").forEach((region) => region.remove());
  state.progress = [];
  state.progressPolls = 0;
  state.posted = [];
  state.deleted = [];
  state.toasts = [];
});

function show(space: Space, tab: string | null = null) {
  state.space = space;
  return renderInApp(<KnowledgePage />, {
    appContext: testAppContext({ permissions: ["admin"] }),
    route: `/spaces/space-1/knowledge${tab ? `?tab=${tab}` : ""}`
  });
}

const liveRegion = () => document.querySelector("[data-astryx-live-region='polite']");

describe("KnowledgePage", () => {
  it.each(["representative", "recovery"])(
    "keeps disabled %s fixtures out of live import",
    (scenario) => {
      const { rerender } = show(makeSpace());
      setRoute(`/spaces/space-1/knowledge?sharepoint_fixture=${scenario}`);
      rerender(<KnowledgePage />);
      const action = screen.getByRole("button", { name: "Importera kunskap" });
      fireEvent.click(action);
      expect(screen.queryByRole("region", { name: "Dokumentcenter – demokälla" })).toBeNull();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.queryByRole("button", { name: "SharePoint-demo" })).toBeNull();
    }
  );

  it("follows an external same-route tab change and defaults an unknown tab", () => {
    const { rerender } = show(makeSpace());
    expect(screen.getByRole("tabpanel", { name: "Samlingar" })).toBeTruthy();
    setRoute("/spaces/space-1/knowledge?tab=websites");
    rerender(<KnowledgePage />);
    expect(screen.getByRole("tabpanel", { name: "Webbplatser" })).toBeTruthy();
    setRoute("/spaces/space-1/knowledge?tab=unknown");
    rerender(<KnowledgePage />);
    expect(screen.getByRole("tabpanel", { name: "Samlingar" })).toBeTruthy();
  });

  it("keeps the Kunskap heading and tabs, with one create button in an empty space", async () => {
    const { container } = show(makeSpace());

    expect(screen.getByRole("heading", { level: 1, name: "Kunskap" })).toBeTruthy();
    const tablist = screen.getByRole("tablist", { name: "Kunskapskällor" });
    expect(within(tablist).getAllByRole("tab")).toHaveLength(3);
    const collections = within(tablist).getByRole("tab", { name: "Samlingar" });
    expect(collections.getAttribute("aria-selected")).toBe("true");
    expect(within(tablist).getByRole("tab", { name: "Webbplatser" })).toBeTruthy();
    expect(within(tablist).getByRole("tab", { name: "Integrationer" })).toBeTruthy();
    expect(screen.getByRole("tabpanel", { name: "Samlingar" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Inga samlingar ännu" })).toBeTruthy();
    const create = screen.getAllByRole("button", { name: "Skapa samling" });
    expect(create).toHaveLength(1);
    await expectNoAxeViolations(container);

    fireEvent.click(create[0]!);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByLabelText(/Namn/)).toBeTruthy();
  });

  it("lists collections in a bordered table with status and a named row menu", async () => {
    const { container } = show(
      makeSpace({
        collections: [
          makeCollection(),
          makeCollection({
            id: "c2",
            name: "Tom samling",
            metadata: { num_info_blobs: 0, size: 0 }
          })
        ]
      })
    );

    // One embedding model: no model headings, so the table takes the tab's name.
    const table = screen.getByRole("table", { name: "Samlingar" });
    const policy = within(table).getByRole("link", { name: "Upphandlingspolicy" }).closest("tr")!;
    expect(within(policy).getByText("42 filer")).toBeTruthy();
    expect(within(policy).getByText("Indexerad")).toBeTruthy();
    const empty = within(table).getByRole("link", { name: "Tom samling" }).closest("tr")!;
    expect(within(empty).getByText("Tom")).toBeTruthy();
    expect(
      within(policy).getByRole("button", { name: "Fler åtgärder för Upphandlingspolicy" })
    ).toBeTruthy();
    // As wide as the filter on Assistenter and Appar, so it keeps its size across the tabs.
    const filter = screen.getByRole("textbox", { name: "Filtrera samlingar" });
    expect(filter.closest(".max-w-sm")!.className).toContain("sm:w-96");
    await expectNoAxeViolations(container);
  });

  it("sorts collections by their column headers", () => {
    show(
      makeSpace({
        collections: [
          makeCollection({ id: "b", name: "Budget", metadata: { num_info_blobs: 3, size: 0 } }),
          makeCollection({ id: "a", name: "Ärenden", metadata: { num_info_blobs: 9, size: 0 } }),
          makeCollection({ id: "c", name: "Avtal", metadata: { num_info_blobs: 1, size: 0 } })
        ]
      })
    );
    const names = () =>
      within(screen.getByRole("table"))
        .getAllByRole("link")
        .map((link) => link.textContent);

    // A sort button is named by its column; the column header says the direction.
    const column = (name: string) => screen.getByRole("columnheader", { name });
    const sortBy = (name: string) =>
      fireEvent.click(within(column(name)).getByRole("button", { name }));

    // Name, ascending, in Swedish order (Ä after Z).
    expect(names()).toEqual(["Avtal", "Budget", "Ärenden"]);
    expect(column("Namn").getAttribute("aria-sort")).toBe("ascending");

    sortBy("Innehåll");
    expect(names()).toEqual(["Avtal", "Budget", "Ärenden"]);
    expect(column("Innehåll").getAttribute("aria-sort")).toBe("ascending");
    expect(column("Namn").getAttribute("aria-sort")).toBeNull();
    sortBy("Innehåll");
    expect(names()).toEqual(["Ärenden", "Budget", "Avtal"]);
    expect(column("Innehåll").getAttribute("aria-sort")).toBe("descending");
  });

  it("shows website crawl states as status dots with text", async () => {
    const failed = makeWebsite({
      id: "w2",
      name: "Intranätet",
      latest_crawl: { ...(makeWebsite().latest_crawl as object), status: "failed" }
    });
    const { container } = show(
      makeSpace({ websites: [makeWebsite({ latest_crawl: null }), failed] }),
      "websites"
    );

    const table = screen.getByRole("table", { name: "Webbplatser" });
    // The run's own state, as on the website page and the admin crawler page.
    expect(within(table).getByText("Inte indexerad ännu")).toBeTruthy();
    expect(within(table).getByText("Misslyckades")).toBeTruthy();
    expect(within(table).getAllByRole("link", { name: /Gå till webbplats/ })).toHaveLength(2);
    await expectNoAxeViolations(container);
  });

  it("updates a running website to indexed without reloading the page", async () => {
    const running = makeWebsite({
      latest_crawl: { ...(makeWebsite().latest_crawl as object), status: "in progress" }
    });
    show(makeSpace({ websites: [running] }), "websites");
    expect(screen.getByText("Pågår")).toBeTruthy();

    state.space = makeSpace({
      websites: [
        makeWebsite({
          latest_crawl: { ...(makeWebsite().latest_crawl as object), status: "complete" }
        })
      ]
    });
    expect(await screen.findByText("Klar", undefined, { timeout: 5_000 })).toBeTruthy();
  });

  it("selects websites for a bulk sync", () => {
    show(
      makeSpace({ websites: [makeWebsite(), makeWebsite({ id: "w2", name: "Intranätet" })] }),
      "websites"
    );
    expect(screen.getByRole("button", { name: "Anslut webbplats" })).toBeTruthy();

    fireEvent.click(screen.getByRole("checkbox", { name: "Markera Intranätet" }));
    expect(screen.getByRole("button", { name: "Synkronisera valda (1)" })).toBeTruthy();
    // The selection toolbar (Astryx TableSelectionToolbar) names the count and
    // offers "clear"; the tab's own actions stay where they were.
    const bulk = screen.getByRole("toolbar", { name: "Åtgärder för valda webbplatser" });
    expect(within(bulk).getByText("1 vald webbplats")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Anslut webbplats" })).toBeTruthy();

    fireEvent.click(screen.getByRole("checkbox", { name: "Markera alla rader" }));
    expect(screen.getByRole("button", { name: "Synkronisera valda (2)" })).toBeTruthy();
    expect(within(bulk).getByText("2 valda webbplatser")).toBeTruthy();

    fireEvent.click(within(bulk).getByRole("button", { name: "Rensa val" }));
    expect(screen.queryByRole("toolbar", { name: "Åtgärder för valda webbplatser" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Synkronisera valda (2)" })).toBeNull();
  });

  it("lists one row per source with its state, and leads to each source's page", async () => {
    const credentials =
      "SharePoint credentials are invalid or expired; an administrator must reconnect the integration";
    const { container } = show(
      makeSpace({
        integrations: [
          makeIntegration({
            id: "i1",
            name: "Ärendehandbok",
            integration_type: "confluence",
            metadata: { size: 0, last_synced_at: "2026-09-20T08:00:00Z", document_count: 5 }
          }),
          makeIntegration({
            id: "i2",
            name: "Avtalsmallar",
            metadata: { size: 0, last_synced_at: null, sharepoint_subscription_expires_at: null }
          }),
          makeIntegration({ id: "i3", name: "Mall 1", wrapper_id: "w1", wrapper_name: "Byggnad" }),
          makeIntegration({
            id: "i4",
            name: "Mall 2",
            wrapper_id: "w1",
            wrapper_name: "Byggnad",
            metadata: { size: 0, last_sync_status: "error", last_sync_error: credentials }
          })
        ]
      }),
      "integrations"
    );

    const table = await screen.findByRole("table", { name: "Integrationer" });
    const rows = () => within(table).getAllByRole("row").slice(1);
    const sources = () => rows().map((row) => within(row).getAllByRole("link")[0]!.textContent);
    // Name, ascending, in Swedish order (Ä after Z); a wrapper is one source.
    expect(sources()).toEqual(["Avtalsmallar", "Byggnad", "Ärendehandbok"]);
    expect(within(table).getByRole("link", { name: "Byggnad" }).getAttribute("href")).toBe(
      "/spaces/space-1/knowledge/integrations/wrapper/w1"
    );
    expect(within(table).getByRole("link", { name: "Avtalsmallar" }).getAttribute("href")).toBe(
      "/spaces/space-1/knowledge/integrations/i2"
    );
    const row = (name: string) => within(table).getByRole("link", { name }).closest("tr")!;
    expect(within(row("Avtalsmallar")).getByText("Väntar på första synken")).toBeTruthy();
    expect(within(row("Byggnad")).getByText("Behöver åtgärd")).toBeTruthy();
    expect(within(row("Byggnad")).getByText("2 mappar")).toBeTruthy();
    expect(within(row("Ärendehandbok")).getByText("Aktuell")).toBeTruthy();

    // Only the refused sign-in gets a banner: no space member can fix it. It is
    // not an assertive alert, read out again on every visit to the tab.
    expect(screen.getByText("1 källa uppdateras inte")).toBeTruthy();
    expect(document.querySelector("[role='alert']")).toBeNull();
    expect(screen.getByRole("link", { name: "Öppna källan" }).getAttribute("href")).toBe(
      "/spaces/space-1/knowledge/integrations/wrapper/w1?tab=problems"
    );
    await expectNoAxeViolations(container);

    fireEvent.click(screen.getByRole("radio", { name: "Behöver åtgärd 1" }));
    expect(sources()).toEqual(["Byggnad"]);
    fireEvent.click(screen.getByRole("radio", { name: "Alla 3" }));

    fireEvent.click(within(table).getByRole("button", { name: "Status" }));
    expect(sources()[0]).toBe("Byggnad");
  });

  it("shows a running sync as progress on its source", async () => {
    state.progress = [
      {
        integration_knowledge_id: "i1",
        sync_type: "full",
        phase: "processing",
        started_at: "2026-10-15T10:00:00Z",
        updated_at: "2026-10-15T10:01:00Z",
        total: null,
        done: 3,
        indexed: 3,
        unchanged: 0,
        skipped: 0,
        deleted: 0
      }
    ];
    show(
      makeSpace({ integrations: [makeIntegration({ id: "i1", name: "Avtalsmallar" })] }),
      "integrations"
    );

    expect(
      await screen.findByRole("progressbar", { name: "Synkförlopp för Avtalsmallar" })
    ).toBeTruthy();
    expect(screen.getByText("Synkar · 3 klara")).toBeTruthy();
    const row = screen.getByRole("link", { name: "Avtalsmallar" }).closest("tr")!;
    expect(within(row).getByText("Uppdateras nu")).toBeTruthy();
  });

  it("sorts by the last update, or the last attempt for a source that never finished a sync", () => {
    show(
      makeSpace({
        integrations: [
          makeIntegration({
            id: "i1",
            name: "Avtal",
            metadata: { size: 0, last_synced_at: "2026-10-01T08:00:00Z", document_count: 1 }
          }),
          makeIntegration({
            id: "i2",
            name: "Bygglov",
            metadata: {
              size: 0,
              last_sync_status: "error",
              last_sync_error: "Graph timeout",
              last_sync_attempted_at: "2026-10-10T08:00:00Z"
            }
          }),
          makeIntegration({
            id: "i3",
            name: "Cirkulär",
            metadata: { size: 0, last_synced_at: "2026-10-05T08:00:00Z", document_count: 1 }
          })
        ]
      }),
      "integrations"
    );
    const table = screen.getByRole("table", { name: "Integrationer" });
    fireEvent.click(within(table).getByRole("button", { name: "Uppdaterad" }));
    const sources = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("link")[0]!.textContent);
    expect(sources).toEqual(["Avtal", "Cirkulär", "Bygglov"]);
  });

  it("has one sign-in notice, status filter and search above every embedding model's table", async () => {
    const other = { id: "embed-2", name: "text-embedding-3" };
    const signInRefused = {
      size: 0,
      last_sync_status: "error",
      last_sync_error:
        "SharePoint credentials are invalid or expired; an administrator must reconnect the integration"
    };
    show(
      makeSpace({
        integrations: [
          makeIntegration({ id: "i1", name: "Avtal", metadata: signInRefused }),
          makeIntegration({
            id: "i2",
            name: "Bygglov",
            embedding_model: other,
            metadata: signInRefused
          }),
          makeIntegration({
            id: "i3",
            name: "Cirkulär",
            embedding_model: other,
            metadata: { size: 0, last_synced_at: "2026-10-01T08:00:00Z", document_count: 2600 }
          })
        ],
        overrides: {
          embedding_models: [
            { id: "embed-1", name: "multilingual-e5-large", nickname: null, is_deprecated: false },
            { ...other, nickname: null, is_deprecated: false }
          ]
        }
      }),
      "integrations"
    );
    const names = (table: HTMLElement) =>
      within(table)
        .getAllByRole("row")
        .slice(1)
        .map((row) => within(row).getAllByRole("link")[0]!.textContent);

    expect(screen.getAllByText("2 källor uppdateras inte")).toHaveLength(1);
    expect(screen.getAllByRole("radio", { name: /^Alla/ })).toHaveLength(1);
    expect(screen.getAllByRole("textbox", { name: "Filtrera integrationer" })).toHaveLength(1);
    // Many status segments and the filter wrap instead of pushing the page sideways.
    const statusRow = screen
      .getByRole("radiogroup", { name: "Filtrera på status" })
      .closest(".lg\\:flex-row")!;
    expect(statusRow.className).toContain("lg:flex-wrap");
    const second = screen.getByRole("table", { name: "Text Embedding 3" });
    expect(within(second).getByText("2 600")).toBeTruthy();

    // "Show them" filters every group and goes away; focus stays on the notice.
    const notice = screen.getByText("2 källor uppdateras inte").closest<HTMLElement>("[tabindex]")!;
    const showThem = screen.getByRole("button", { name: "Visa dem" });
    showThem.focus();
    fireEvent.click(showThem);
    expect(screen.queryByRole("button", { name: "Visa dem" })).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(notice));
    expect(names(screen.getByRole("table", { name: "multilingual-e5-large" }))).toEqual(["Avtal"]);
    expect(names(screen.getByRole("table", { name: "Text Embedding 3" }))).toEqual(["Bygglov"]);

    // The search spans the groups; a group it empties is left out.
    fireEvent.change(screen.getByRole("textbox", { name: "Filtrera integrationer" }), {
      target: { value: "bygg" }
    });
    expect(screen.queryByRole("table", { name: "multilingual-e5-large" })).toBeNull();
    expect(names(screen.getByRole("table", { name: "Text Embedding 3" }))).toEqual(["Bygglov"]);
    await expectNoAxeViolations(document.body);
  });

  it("keeps the status filter and a way back when the chosen filter no longer matches", async () => {
    const failing = { size: 0, last_sync_status: "error", last_sync_error: "Graph timeout" };
    const wrapped = { wrapper_id: "w1", wrapper_name: "Byggnad" };
    const { container, queryClient } = show(
      makeSpace({
        integrations: [
          makeIntegration({ id: "i1", name: "Mall 1", ...wrapped }),
          makeIntegration({ id: "i2", name: "Mall 2", ...wrapped }),
          makeIntegration({ id: "i3", name: "HR-handboken", metadata: failing })
        ]
      }),
      "integrations"
    );
    fireEvent.click(await screen.findByRole("radio", { name: "Behöver åtgärd 1" }));
    screen.getByRole("link", { name: "HR-handboken" }).focus();

    // The wrapper is deleted and HR-handboken recovers: one source, none failing.
    state.space = makeSpace({
      integrations: [
        makeIntegration({
          id: "i3",
          name: "HR-handboken",
          metadata: { size: 0, last_synced_at: "2026-10-14T08:00:00Z", document_count: 4 }
        })
      ]
    });
    await act(() => queryClient.invalidateQueries({ queryKey: ["spaces", "space-1"] }));

    const showAll = await screen.findByRole("button", { name: "Visa alla" });
    // The focused link went with the table; the filter in use takes focus, not <body>.
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("radio", { name: "Behöver åtgärd 0" }))
    );
    expect(screen.getByText("Inga källor matchar filtret.", { selector: "p" })).toBeTruthy();
    expect(screen.queryByText("Inga resultat hittades")).toBeNull();
    expect(screen.getByRole("radiogroup", { name: "Filtrera på status" })).toBeTruthy();
    await waitFor(() => expect(liveRegion()?.textContent).toBe("Inga källor matchar filtret."));
    await expectNoAxeViolations(container);

    showAll.focus();
    fireEvent.click(showAll);
    expect(screen.getByRole("link", { name: "HR-handboken" })).toBeTruthy();
    // The pressed button is gone; focus is on the filter now in use, which stays.
    const all = screen.getByRole("radio", { name: "Alla 1" });
    expect(document.activeElement).toBe(all);
    expect(all.getAttribute("aria-checked")).toBe("true");
    expect(screen.getByRole("radiogroup", { name: "Filtrera på status" })).toBeTruthy();
  });

  it("says when some folders of a source still wait for their first sync", () => {
    const wrapped = { wrapper_id: "w1", wrapper_name: "Byggnad" };
    show(
      makeSpace({
        integrations: [
          makeIntegration({
            id: "i1",
            name: "Mall 1",
            ...wrapped,
            metadata: { size: 0, last_synced_at: "2026-10-14T08:00:00Z", document_count: 4 }
          }),
          makeIntegration({
            id: "i2",
            name: "Mall 2",
            ...wrapped,
            metadata: { size: 0, last_synced_at: null }
          }),
          makeIntegration({
            id: "i3",
            name: "Avtal",
            metadata: { size: 0, last_synced_at: "2026-10-14T08:00:00Z", document_count: 2 }
          })
        ]
      }),
      "integrations"
    );

    const row = screen.getByRole("link", { name: "Byggnad" }).closest("tr")!;
    expect(within(row).getByText("Aktuell")).toBeTruthy();
    expect(within(row).getByText("1 mapp väntar på sin första synk")).toBeTruthy();

    fireEvent.click(screen.getByRole("radio", { name: "Väntar 1" }));
    const table = screen.getByRole("table", { name: "Integrationer" });
    expect(
      within(table)
        .getAllByRole("row")
        .slice(1)
        .map((tr) => within(tr).getAllByRole("link")[0]!.textContent)
    ).toEqual(["Byggnad"]);
  });

  it("sorts a source that syncs right now as the most recently updated", async () => {
    state.progress = [
      {
        integration_knowledge_id: "i1",
        sync_type: "delta",
        phase: "processing",
        started_at: "2026-10-15T10:00:00Z",
        updated_at: "2026-10-15T10:01:00Z",
        total: null,
        done: 1,
        indexed: 1,
        unchanged: 0,
        skipped: 0,
        deleted: 0
      }
    ];
    show(
      makeSpace({
        integrations: [
          makeIntegration({
            id: "i1",
            name: "Avtal",
            metadata: { size: 0, last_synced_at: "2026-10-01T08:00:00Z", document_count: 1 }
          }),
          makeIntegration({
            id: "i2",
            name: "Bygglov",
            metadata: { size: 0, last_synced_at: "2026-10-10T08:00:00Z", document_count: 1 }
          }),
          makeIntegration({
            id: "i3",
            name: "Cirkulär",
            metadata: { size: 0, last_synced_at: "2026-10-05T08:00:00Z", document_count: 1 }
          })
        ]
      }),
      "integrations"
    );
    const table = screen.getByRole("table", { name: "Integrationer" });
    await within(table).findByText("Uppdateras nu");

    fireEvent.click(within(table).getByRole("button", { name: "Uppdaterad" }));
    const sources = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("link")[0]!.textContent);
    // Oldest first: Avtal synced last on 1 October, but it is updating now.
    expect(sources).toEqual(["Cirkulär", "Bygglov", "Avtal"]);
  });

  it("heads the empty result under the model groups' headings when the search empties them all", () => {
    const other = { id: "embed-2", name: "text-embedding-3" };
    show(
      makeSpace({
        integrations: [
          makeIntegration({ id: "i1", name: "Avtal" }),
          makeIntegration({ id: "i2", name: "Bygglov", embedding_model: other })
        ],
        overrides: {
          embedding_models: [
            { id: "embed-1", name: "multilingual-e5-large", nickname: null, is_deprecated: false },
            { ...other, nickname: null, is_deprecated: false }
          ]
        }
      }),
      "integrations"
    );
    // Beside the sidebar the page's "Kunskap" is the h1, so its groups are h2s.
    expect(screen.getByRole("heading", { level: 2, name: "Text Embedding 3" })).toBeTruthy();

    fireEvent.change(screen.getByRole("textbox", { name: "Filtrera integrationer" }), {
      target: { value: "ekonomi" }
    });

    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getByRole("heading", { level: 2, name: "Inga resultat hittades" })).toBeTruthy();
  });

  it("announces a refused sign-in politely when it happens, not on every visit", async () => {
    const signInRefused = {
      size: 0,
      last_sync_status: "error",
      last_sync_error:
        "SharePoint credentials are invalid or expired; an administrator must reconnect the integration"
    };
    const avtal = makeIntegration({ id: "i1", name: "Avtal", metadata: signInRefused });
    const { queryClient } = show(
      makeSpace({ integrations: [avtal, makeIntegration({ id: "i2", name: "Bygglov" })] }),
      "integrations"
    );
    // Already there when the tab opened: the banner shows it, nothing is read out.
    expect(screen.getByText("1 källa uppdateras inte")).toBeTruthy();
    expect(liveRegion()?.textContent ?? "").toBe("");

    state.space = makeSpace({
      integrations: [avtal, makeIntegration({ id: "i2", name: "Bygglov", metadata: signInRefused })]
    });
    const said = recordAnnouncements();
    await act(() => queryClient.invalidateQueries({ queryKey: ["spaces", "space-1"] }));

    await waitFor(() => expect(said).toEqual(["2 källor uppdateras inte"]));
  });

  it("polls the sync progress only on the integrations tab of a space with its own", async () => {
    const own = makeSpace({ integrations: [makeIntegration({ id: "i1", name: "Avtal" })] });
    show(own);
    expect(screen.getByRole("tab", { name: "Samlingar" }).getAttribute("aria-selected")).toBe(
      "true"
    );
    await act(async () => {});
    expect(state.progressPolls).toBe(0);

    fireEvent.click(screen.getByRole("tab", { name: "Integrationer" }));
    await waitFor(() => expect(state.progressPolls).toBe(1));
    cleanup();

    // Only a source shared in from another space: it syncs there.
    state.progressPolls = 0;
    show(
      makeSpace({ integrations: [makeIntegration({ id: "i9", space_id: "space-0" })] }),
      "integrations"
    );
    expect(screen.getByRole("heading", { name: "Inga integrationer ännu" })).toBeTruthy();
    await act(async () => {});
    expect(state.progressPolls).toBe(0);
  });

  it("offers the next step for integrations in the empty state", () => {
    show(makeSpace(), "integrations");
    expect(screen.getByRole("heading", { name: "Inga integrationer ännu" })).toBeTruthy();
    expect(screen.getByText(/^Importera innehåll från en ansluten tjänst/)).toBeTruthy();
  });

  it("moves focus to the tab panel when a deleted collection's row goes away", async () => {
    show(makeSpace({ collections: [makeCollection()] }));
    // What the space holds once the collection is gone.
    state.space = makeSpace();

    const menuButton = screen.getByRole("button", { name: "Fler åtgärder för Upphandlingspolicy" });
    menuButton.focus();
    fireEvent.click(menuButton);
    fireEvent.click(await screen.findByRole("menuitem", { name: "Ta bort" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Radera samling" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Ta bort" }));

    await waitFor(() => expect(state.deleted).toEqual(["/api/v1/groups/{id}/ collection-1"]));
    await screen.findByRole("heading", { name: "Inga samlingar ännu" });
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("tabpanel", { name: "Samlingar" }))
    );
  });

  it("offers no move between spaces for a collection", async () => {
    show(makeSpace({ collections: [makeCollection()] }));
    fireEvent.click(screen.getByRole("button", { name: "Fler åtgärder för Upphandlingspolicy" }));
    await screen.findByRole("menuitem", { name: "Ta bort" });
    expect(screen.queryByRole("menuitem", { name: "Flytta" })).toBeNull();
  });

  it("announces how many collections match the filter", async () => {
    show(
      makeSpace({
        collections: [makeCollection(), makeCollection({ id: "c2", name: "Avtal" })]
      })
    );
    fireEvent.change(screen.getByRole("textbox", { name: "Filtrera samlingar" }), {
      target: { value: "avtal" }
    });
    await waitFor(() => expect(liveRegion()?.textContent).toBe("1 träff"));
  });

  it("names each embedding model's table by its heading", () => {
    const other = {
      id: "embed-2",
      name: "text-embedding-3",
      nickname: "Sökmodell",
      provider_name: "Berget"
    };
    show(
      makeSpace({
        websites: [
          makeWebsite(),
          makeWebsite({ id: "w2", name: "Intranätet", embedding_model: other })
        ],
        overrides: {
          embedding_models: [
            { id: "embed-1", name: "multilingual-e5-large", nickname: null, is_deprecated: false },
            { ...other, is_deprecated: false }
          ]
        }
      }),
      "websites"
    );

    // Each group's "select all" checkbox is told apart by its table's name.
    const first = screen.getByRole("table", { name: "multilingual-e5-large" });
    const second = screen.getByRole("table", { name: "Sökmodell (Berget)" });
    expect(within(first).getByRole("checkbox", { name: "Markera alla rader" })).toBeTruthy();
    expect(within(second).getByRole("link", { name: "Intranätet" })).toBeTruthy();
  });

  it("syncs only the selected websites on screen and reports partial failures", async () => {
    show(
      makeSpace({ websites: [makeWebsite(), makeWebsite({ id: "w2", name: "Intranätet" })] }),
      "websites"
    );
    fireEvent.click(screen.getByRole("checkbox", { name: "Markera alla rader" }));
    expect(screen.getByRole("button", { name: "Synkronisera valda (2)" })).toBeTruthy();

    // The filter hides one of the two selected websites: it is not synced.
    fireEvent.change(screen.getByRole("textbox", { name: "Filtrera webbplatser" }), {
      target: { value: "intranät" }
    });
    state.bulkResult = {
      total: 1,
      queued: 0,
      failed: 1,
      crawl_runs: [],
      errors: [{ website_id: "w2", error: "Tidsgränsen överskreds" }]
    };
    fireEvent.click(screen.getByRole("button", { name: "Synkronisera valda (1)" }));

    await waitFor(() =>
      expect(state.posted).toEqual([
        { path: "/api/v1/websites/bulk/run/", body: { website_ids: ["w2"] } }
      ])
    );
    await waitFor(() =>
      expect(state.toasts).toEqual([
        {
          kind: "error",
          message:
            "De valda synkroniseringarna kunde inte startas. Kontrollera statusen och försök igen.",
          description: undefined
        }
      ])
    );
    // The website that could not be synced stays selected, for a retry.
    expect(screen.getByRole("button", { name: "Synkronisera valda (1)" })).toBeTruthy();
  });

  it("stops selected crawls only within the visible filter", async () => {
    const running = (id: string, name: string) =>
      makeWebsite({
        id,
        name,
        latest_crawl: {
          ...(makeWebsite().latest_crawl as object),
          id: `run-${id}`,
          status: "in progress",
          phase: "running",
          outcome: null
        }
      });
    show(
      makeSpace({ websites: [running("w1", "Webben"), running("w2", "Intranätet")] }),
      "websites"
    );
    fireEvent.click(screen.getByRole("checkbox", { name: "Markera alla rader" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Filtrera webbplatser" }), {
      target: { value: "intranät" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Stoppa valda (1)" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Stoppa aktiva synkroniseringar? (1)"
    });
    state.bulkResult = {
      total: 1,
      stopped: 1,
      not_running: 0,
      failed: 0,
      crawl_runs: [],
      errors: []
    };
    fireEvent.click(within(dialog).getByRole("button", { name: "Stoppa" }));
    await waitFor(() =>
      expect(state.posted).toEqual([
        { path: "/api/v1/websites/bulk/stop/", body: { website_ids: ["w2"] } }
      ])
    );
  });

  it.each([1, 0])(
    "reports stopping active crawls, including when they already ended (%s stopped)",
    async (stopped) => {
      const running = (id: string, name: string) =>
        makeWebsite({
          id,
          name,
          latest_crawl: {
            ...(makeWebsite().latest_crawl as object),
            id: `run-${id}`,
            status: "in progress",
            phase: "running",
            outcome: null
          }
        });
      show(
        makeSpace({ websites: [running("w1", "Intranätet"), makeWebsite({ id: "w2" })] }),
        "websites"
      );

      fireEvent.click(screen.getByRole("button", { name: "Stoppa alla aktiva (1)" }));
      const dialog = await screen.findByRole("alertdialog", {
        name: "Stoppa aktiva synkroniseringar? (1)"
      });
      state.bulkResult = {
        total: 1,
        stopped,
        not_running: 1 - stopped,
        failed: 0,
        crawl_runs: [],
        errors: []
      };
      fireEvent.click(within(dialog).getByRole("button", { name: "Stoppa" }));

      await waitFor(() =>
        expect(state.posted).toEqual([
          { path: "/api/v1/websites/bulk/stop/", body: { website_ids: ["w1"] } }
        ])
      );
      await waitFor(() =>
        expect(state.toasts).toEqual([
          stopped
            ? { kind: "success", message: "Skickade stoppbegäranden: 1." }
            : { kind: "info", message: "De valda synkroniseringarna hade redan avslutats." }
        ])
      );
    }
  );

  it("lets a delete-only user select websites and only removes those they may delete", async () => {
    show(
      makeSpace({
        resourcePermissions: ["read", "delete"],
        websites: [makeWebsite(), makeWebsite({ id: "read-only", permissions: ["read"] })]
      }),
      "websites"
    );
    fireEvent.click(screen.getByRole("checkbox", { name: "Markera alla rader" }));
    expect(screen.queryByRole("button", { name: /Synkronisera valda/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Ta bort valda (1)" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Ta bort webbplatskällor? (1)" });
    state.bulkResult = { total: 1, deleted: 1, not_found: 0, failed: 0, errors: [] };
    fireEvent.click(within(dialog).getByRole("button", { name: "Ta bort källor" }));
    await waitFor(() =>
      expect(state.posted).toEqual([
        { path: "/api/v1/websites/bulk/delete/", body: { website_ids: ["website-1"] } }
      ])
    );
  });

  it("removes selected websites through the bulk endpoint and keeps the ones that wait for the crawler", async () => {
    show(
      makeSpace({ websites: [makeWebsite(), makeWebsite({ id: "w2", name: "Intranätet" })] }),
      "websites"
    );
    fireEvent.click(screen.getByRole("checkbox", { name: "Markera alla rader" }));
    fireEvent.click(screen.getByRole("button", { name: "Ta bort valda (2)" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Ta bort webbplatskällor? (2)" });
    state.bulkResult = {
      total: 2,
      deleted: 1,
      not_found: 0,
      failed: 1,
      errors: [{ website_id: "w2", error: "crawl_stop_requested" }]
    };
    fireEvent.click(within(dialog).getByRole("button", { name: "Ta bort källor" }));

    await waitFor(() =>
      expect(state.posted).toEqual([
        { path: "/api/v1/websites/bulk/delete/", body: { website_ids: ["website-1", "w2"] } }
      ])
    );
    await waitFor(() => expect(state.toasts.map((toast) => toast.kind)).toEqual(["info"]));
    expect(state.toasts[0]!.message).toMatch(/^Vissa källor togs bort\./);
    // The website the crawler still has to stop stays selected.
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Ta bort valda (1)" })).toBeTruthy()
    );
  });

  it("shows why crawls failed, what failed and when the next crawl runs", () => {
    const day = 24 * 60 * 60 * 1000;
    const daysAgo = (days: number) => new Date(Date.now() - days * day).toISOString();
    const crawl = (overrides: Record<string, unknown>) => ({
      ...(makeWebsite().latest_crawl as Record<string, unknown>),
      ...overrides
    });
    show(
      makeSpace({
        websites: [
          makeWebsite({
            id: "failed",
            name: "Trasig",
            latest_crawl: crawl({ status: "failed", failure_code: "timed_out" })
          }),
          makeWebsite({
            id: "warnings",
            name: "Varningar",
            update_interval: "daily",
            latest_crawl: crawl({ pages_failed: 1, finished_at: daysAgo(1) })
          }),
          makeWebsite({
            id: "stale",
            name: "Gammal",
            update_interval: "never",
            last_indexed_at: daysAgo(12),
            latest_crawl: crawl({ finished_at: daysAgo(12) })
          }),
          makeWebsite({ id: "new", name: "Ny", latest_crawl: null })
        ]
      }),
      "websites"
    );

    const row = (name: string) => screen.getByRole("link", { name }).closest("tr")!;
    const cells = (name: string) => within(row(name)).getAllByRole("cell");
    // Status (visible detail, no tooltip), then Senast indexerad, then Automatiska uppdateringar.
    expect(cells("Trasig")[3]!.textContent).toBe(
      "MisslyckadesWebbplatsen svarade inte inom tidsgränsen. Försök igen senare.Visa detaljer"
    );
    expect(cells("Trasig")[4]!.textContent).toBe("—");
    // The failed pages link to the run's details.
    expect(cells("Varningar")[3]!.textContent).toBe("Delvis klarKunde inte indexeras:Sidor: 1");
    expect(
      within(cells("Varningar")[3]!).getByRole("button", {
        name: "Sidor: 1, visa de som inte kunde indexeras"
      })
    ).toBeTruthy();
    expect(cells("Varningar")[5]!.textContent).toMatch(/^Varje dagNästa indexering: \d/);
    expect(cells("Gammal")[4]!.textContent).toMatch(/Över 10 dagar sedan$/);
    expect(cells("Gammal")[5]!.textContent).toBe("Aldrig");
    expect(cells("Ny")[5]!.textContent).toBe(
      "VeckovisNästa indexering schemaläggs efter den första"
    );
    expect(screen.getByRole("table").querySelector("tbody [title]")).toBeNull();
  });

  it("explains a missing create permission in text instead of a tooltip", () => {
    show(makeSpace({ resourcePermissions: ["read"] }));
    expect(screen.queryByRole("button", { name: "Skapa samling" })).toBeNull();
    expect(
      screen.getByText(/Du har inte behörighet att lägga till samlingar/, { selector: "span" })
    ).toBeTruthy();
  });
});

/*
 * Decision 9: a knowledge table keeps all its columns where it shows (from
 * 768 px) and scrolls sideways with its name held in view. Its short columns
 * are as wide as what they hold, so an iPad shows it whole; held upright, only
 * the websites table needs more than the room beside the icon rail.
 */
describe("knowledge tables on tablets", () => {
  // What an iPad held upright (820 px) or sideways (1180 px) leaves a space's
  // table: the shell's 8 px insets and gap, the 64 px icon rail, the page's
  // 24 px insets and the frame's border.
  const IPAD_PORTRAIT_WIDTH = 682;
  const IPAD_LANDSCAPE_WIDTH = 1042;
  // Headers of the columns held in view (Astryx offsets them from the start).
  const pinned = (table: HTMLElement) =>
    within(table)
      .getAllByRole("columnheader")
      .filter((cell) => cell.style.insetInlineStart)
      .map((cell) => cell.textContent);
  const minWidth = (table: HTMLElement) => Number.parseFloat(table.style.minWidth);

  it("holds a collection's name in view and fits an iPad", () => {
    setViewport("tablet-portrait");
    show(makeSpace({ collections: [makeCollection()] }));
    const table = screen.getByRole("table", { name: "Samlingar" });
    expect(pinned(table)).toEqual(["Namn"]);
    expect(minWidth(table)).toBeLessThanOrEqual(IPAD_PORTRAIT_WIDTH);
  });

  it("holds a website's checkbox and name in view where it scrolls, and fits an iPad held sideways", () => {
    setViewport("tablet-landscape");
    show(makeSpace({ websites: [makeWebsite()] }), "websites");
    const table = screen.getByRole("table", { name: "Webbplatser" });
    expect(pinned(table)).toEqual([expect.stringContaining("Markera alla rader"), "Webbplats"]);
    expect(minWidth(table)).toBeLessThanOrEqual(IPAD_LANDSCAPE_WIDTH);
  });

  it("holds a source's name in view and fits an iPad", async () => {
    setViewport("tablet-portrait");
    show(makeSpace({ integrations: [makeIntegration()] }), "integrations");
    const table = await screen.findByRole("table", { name: "Integrationer" });
    expect(pinned(table)).toEqual(["Källa"]);
    expect(minWidth(table)).toBeLessThanOrEqual(IPAD_PORTRAIT_WIDTH);
  });
});

/*
 * The artifact's Kunskap board (decision 9): on a phone the source is a mode
 * of one list, chosen with a segmented control, and each source lists rows.
 */
describe("Kunskap on a phone", () => {
  const failing = () =>
    makeWebsite({
      id: "w2",
      name: "Intranätet",
      latest_crawl: { ...(makeWebsite().latest_crawl as object), status: "failed" }
    });

  it("switches sources with a segmented control and lists each as rows", async () => {
    setViewport("phone");
    const { container } = show(
      makeSpace({ collections: [makeCollection()], websites: [makeWebsite(), failing()] })
    );

    expect(screen.queryByRole("table")).toBeNull();
    // A source is a mode of the list on a phone, not a tab: no tabs at all,
    // so nothing is named by a hidden tab (its width sizer doubled the name).
    expect(screen.queryByRole("tablist")).toBeNull();
    expect(screen.getByRole("group", { name: "Samlingar" }).id).toBeTruthy();
    // Still the page's heading for screen readers; the space header shows the page.
    expect(screen.getByRole("heading", { level: 2, name: "Kunskap" })).toBeTruthy();
    const sources = screen.getByRole("radiogroup", { name: "Kunskapskällor" });
    expect(
      within(sources).getByRole("radio", { name: "Samlingar" }).getAttribute("aria-checked")
    ).toBe("true");

    const collections = screen.getByRole("list", { name: "Samlingar" });
    const policy = within(collections).getByRole("link", { name: /^Upphandlingspolicy/ });
    expect(policy.getAttribute("href")).toBe("/spaces/space-1/knowledge/collections/collection-1");
    const row = policy.closest("li")!;
    expect(within(row).getByText(/42 filer/)).toBeTruthy();
    // The tile is as wide as an assistant's or app's, so names line up across the tabs.
    const tile = row.querySelector("span[aria-hidden='true'].shrink-0");
    expect(tile?.className).toContain("size-9");
    // A healthy row says nothing more; its menu sits beside the link.
    expect(within(row).queryByText("Indexerad")).toBeNull();
    const menu = within(row).getByRole("button", { name: "Fler åtgärder för Upphandlingspolicy" });
    expect(policy.contains(menu)).toBe(false);
    await expectNoAxeViolations(container);

    fireEvent.click(within(sources).getByRole("radio", { name: "Webbplatser" }));
    const websites = screen.getByRole("list", { name: "Webbplatser" });
    const healthy = within(websites)
      .getByRole("link", { name: /^www\.upphandlingsmyndigheten\.se/ })
      .closest("li")!;
    expect(within(healthy).getByText(/318 sidor/)).toBeTruthy();
    const intranet = within(websites)
      .getByRole("link", { name: /^Intranätet/ })
      .closest("li")!;
    expect(within(intranet).getByText("Synkfel")).toBeTruthy();
    expect(
      within(intranet).getByRole("link", { name: "Åtgärda Intranätet" }).getAttribute("href")
    ).toBe("/spaces/space-1/knowledge/websites/w2");
    expect(
      within(intranet).getByRole("button", { name: "Fler åtgärder för Intranätet" })
    ).toBeTruthy();
    // Selecting websites for bulk actions is a tablet and desktop task.
    expect(screen.queryByRole("checkbox")).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("lists integration sources as rows, with a fix for one that needs it", async () => {
    setViewport("phone");
    show(
      makeSpace({
        integrations: [
          makeIntegration(),
          makeIntegration({
            id: "i4",
            name: "Mallar",
            metadata: {
              size: 0,
              last_sync_status: "error",
              last_sync_error: "SharePoint OAuth not configured."
            }
          })
        ]
      }),
      "integrations"
    );

    const sources = await screen.findByRole("list", { name: "Integrationer" });
    const mallar = within(sources)
      .getByRole("link", { name: /^Mallar/ })
      .closest("li")!;
    expect(within(mallar).getByText("SharePoint-appen är inte konfigurerad")).toBeTruthy();
    expect(within(mallar).getByRole("link", { name: "Åtgärda Mallar" }).getAttribute("href")).toBe(
      "/spaces/space-1/knowledge/integrations/i4?tab=problems"
    );
    expect(
      within(sources).getByRole("button", { name: "Fler åtgärder för Avtalsmallar" })
    ).toBeTruthy();

    // A search that matches nothing says so, as the table does.
    fireEvent.change(screen.getByRole("textbox", { name: "Filtrera integrationer" }), {
      target: { value: "xyz" }
    });
    expect(screen.getByText("Inga resultat hittades")).toBeTruthy();
  });

  it("offers the sources in a select where the segmented control does not fit", () => {
    setViewport("phone");
    show(makeSpace({ collections: [makeCollection()] }));
    // CSS shows one of the two by the content's width (a container query).
    expect(screen.getByRole("combobox", { name: "Kunskapskällor" })).toBeTruthy();
  });

  it("drops the website bulk toolbar on a phone and keeps the selection for a wider screen", () => {
    setViewport("tablet-portrait");
    show(
      makeSpace({ websites: [makeWebsite(), makeWebsite({ id: "w2", name: "Intranätet" })] }),
      "websites"
    );
    fireEvent.click(screen.getByRole("checkbox", { name: "Markera Intranätet" }));
    const toolbar = () => screen.queryByRole("toolbar", { name: "Åtgärder för valda webbplatser" });
    expect(toolbar()).toBeTruthy();

    act(() => setViewport("phone"));
    expect(toolbar()).toBeNull();
    act(() => setViewport("tablet-portrait"));
    expect(toolbar()).toBeTruthy();
  });

  it("groups rows by embedding model, as the tables do", () => {
    setViewport("phone");
    show(
      makeSpace({
        collections: [
          makeCollection(),
          makeCollection({
            id: "c2",
            name: "Arkiv",
            embedding_model: {
              id: "embed-2",
              name: "text-embedding-3",
              nickname: "Arkivmodell",
              provider_name: "Berget",
              is_org_enabled: false
            }
          })
        ]
      })
    );
    expect(
      within(screen.getByRole("list", { name: "multilingual-e5-large" })).getByRole("link", {
        name: /^Upphandlingspolicy/
      })
    ).toBeTruthy();
    expect(
      within(
        screen.getByRole("list", { name: "Arkivmodell (Berget) (Inaktiverad av administratör)" })
      ).getByRole("link", {
        name: /^Arkiv/
      })
    ).toBeTruthy();
  });

  it("still stops every running crawl", () => {
    setViewport("phone");
    show(
      makeSpace({
        websites: [
          makeWebsite({
            latest_crawl: { ...(makeWebsite().latest_crawl as object), status: "in progress" }
          })
        ]
      }),
      "websites"
    );
    expect(screen.getByRole("button", { name: /^Stoppa alla aktiva/ })).toBeTruthy();
  });

  it("docks the create action at the bottom, once, and leaves the empty state without it", () => {
    setViewport("phone");
    show(makeSpace({ collections: [makeCollection()] }));
    const dock = screen.getByRole("group", { name: "Kunskap, åtgärder" });
    expect(within(dock).getByRole("button", { name: "Skapa samling" })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Skapa samling" })).toHaveLength(1);
    // Its wrapper gives way on the same query as the dock (a turned phone too),
    // so the fixed dock leaves no empty gap behind in the controls row.
    expect(dock.parentElement?.classList).toContain("phone:contents");
    cleanup();

    setViewport("phone");
    show(makeSpace({ collections: [] }));
    expect(screen.getByRole("heading", { name: "Inga samlingar ännu" })).toBeTruthy();
    const docked = screen.getByRole("group", { name: "Kunskap, åtgärder" });
    expect(screen.getAllByRole("button", { name: "Skapa samling" })).toEqual([
      within(docked).getByRole("button", { name: "Skapa samling" })
    ]);
  });

  it("keeps an open create dialog and what was typed when a turn moves the action", async () => {
    setViewport("phone");
    show(makeSpace({ collections: [makeCollection()] }));
    const dock = screen.getByRole("group", { name: "Kunskap, åtgärder" });
    fireEvent.click(within(dock).getByRole("button", { name: "Skapa samling" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText(/Namn/), { target: { value: "Bygglov" } });

    act(() => setViewport("tablet-portrait"));
    expect(screen.getByRole("dialog")).toBe(dialog);
    expect((within(dialog).getByLabelText(/Namn/) as HTMLInputElement).value).toBe("Bygglov");
  });

  it("docks only the primary action: stopping crawls stays with the list", () => {
    setViewport("phone");
    show(
      makeSpace({
        websites: [
          makeWebsite({
            latest_crawl: { ...(makeWebsite().latest_crawl as object), status: "in progress" }
          })
        ]
      }),
      "websites"
    );
    const dock = screen.getByRole("group", { name: "Kunskap, åtgärder" });
    expect(within(dock).getByRole("button", { name: "Anslut webbplats" })).toBeTruthy();
    expect(within(dock).queryByRole("button", { name: /^Stoppa alla aktiva/ })).toBeNull();
  });

  it("docks nothing for someone who may not add knowledge", () => {
    setViewport("phone");
    show(makeSpace({ resourcePermissions: ["read"], collections: [makeCollection()] }));
    expect(screen.queryByRole("group", { name: "Kunskap, åtgärder" })).toBeNull();
  });

  it("keeps focus on the same collection when a turn swaps rows for the table", () => {
    setViewport("phone");
    show(makeSpace({ collections: [makeCollection()] }));
    screen.getByRole("link", { name: /^Upphandlingspolicy/ }).focus();

    act(() => setViewport("tablet-portrait"));
    const table = screen.getByRole("table", { name: "Samlingar" });
    expect(document.activeElement).toBe(
      within(table).getByRole("link", { name: "Upphandlingspolicy" })
    );
  });

  it.each([
    {
      label: "collection",
      data: { collections: [makeCollection()] },
      tab: "collections",
      name: "Upphandlingspolicy",
      action: "Redigera",
      field: "Namn"
    },
    {
      label: "website",
      data: { websites: [makeWebsite({ name: "Webbplatsen" })] },
      tab: "websites",
      name: "Webbplatsen",
      action: "Redigera",
      field: "Visningsnamn"
    },
    {
      label: "integration",
      data: { integrations: [makeIntegration()] },
      tab: "integrations",
      name: "Avtalsmallar",
      action: "Byt namn",
      field: "Namn"
    },
    {
      label: "wrapper",
      data: {
        integrations: [makeIntegration({ wrapper_id: "wrapper-1", wrapper_name: "Avtalsgruppen" })]
      },
      tab: "integrations",
      name: "Avtalsgruppen",
      action: "Byt namn på grupp",
      field: "Namn"
    }
  ])(
    "preserves a $label draft across phone and tablet layouts",
    async ({ data, tab, name: resourceName, action, field }) => {
      setViewport("tablet-portrait");
      show(makeSpace(data), tab);
      fireEvent.click(screen.getByRole("button", { name: `Fler åtgärder för ${resourceName}` }));
      // The menu moves focus into itself on the next frame; let it, as a user would.
      await act(() => new Promise((resolve) => requestAnimationFrame(resolve)));
      fireEvent.click(await screen.findByRole("menuitem", { name: action }));
      const dialog = await screen.findByRole("dialog");
      const name = within(dialog).getByLabelText(field);
      fireEvent.change(name, { target: { value: "Osparat namn" } });
      name.focus();

      for (const viewport of ["phone", "tablet-portrait"] as const) {
        act(() => setViewport(viewport));
        expect(screen.getByRole("dialog")).toBe(dialog);
        expect((name as HTMLInputElement).value).toBe("Osparat namn");
        expect(document.activeElement).toBe(name);
      }
      fireEvent.click(within(dialog).getByRole("button", { name: "Avbryt" }));
      await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("tabpanel")));
    }
  );
});
