// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { EneoApiError } from "@/lib/api/errors";
import { flushAnnouncements, recordAnnouncements, renderInApp } from "@/test/render";
import { replaceUrl } from "@/test/navigation";

const state = vi.hoisted(() => ({
  failLogs: false,
  failAfterReason: false,
  logsStatus: 500,
  exportStarts: false,
  exports: [] as unknown[],
  exportStatus: null as object | null,
  heldList: null as Promise<void> | null,
  requested: [] as string[],
  searches: [] as unknown[],
  total: 1,
  /** Most tests only need one example per page. Use small full pages for row counts. */
  fullPageSize: null as number | null,
  pages: [] as unknown[]
}));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/lib/api/browser", () => ({
  browserApi: {
    POST: (path: string, options: { body: unknown }) => {
      if (path.endsWith("/access-session")) {
        state.failLogs = state.failAfterReason;
        return Promise.resolve({ data: {}, response: new Response() });
      }
      state.exports.push(options.body);
      return state.exportStarts
        ? Promise.resolve({ data: { job_id: "job-1" }, response: new Response() })
        : Promise.reject(new EneoApiError("Session ended", { status: 401 }));
    },
    GET: async (
      path: string,
      options?: { params?: { query?: { search?: string; page?: number } } }
    ) => {
      state.requested.push(path);
      if (path.endsWith("/status")) {
        if (state.exportStatus && !state.failLogs)
          return { data: state.exportStatus, response: new Response("{}") };
        return Promise.reject(new EneoApiError("Session ended", { status: 401 }));
      }
      if (path === "/api/v1/audit/logs") {
        const page = options?.params?.query?.page ?? 1;
        const total = state.total;
        const pageSize = state.fullPageSize ?? 100;
        const totalPages = Math.ceil(total / pageSize);
        state.searches.push(options?.params?.query?.search);
        state.pages.push(page);
        await state.heldList;
        if (state.failLogs) {
          return Promise.reject(
            new EneoApiError("boom", {
              status: state.logsStatus,
              code: state.logsStatus === 401 ? 9070 : 9024
            })
          );
        }
        const remaining = Math.max(0, total - (page - 1) * pageSize);
        return Promise.resolve({
          data: {
            logs: Array.from(
              { length: Math.min(state.fullPageSize ?? 1, remaining) },
              (_, index) => ({
                id: `log-${page}-${index}`,
                tenant_id: "tenant-1",
                actor_id: "5d0c7a2e-0000-4000-8000-000000000001",
                actor_type: "user",
                action: "user_created",
                entity_type: "user",
                entity_id: "5d0c7a2e-0000-4000-8000-000000000002",
                timestamp: "2026-09-25T08:30:00Z",
                description: `Användaren anna.lind@kommun.se skapades (sida ${page})`,
                metadata: {},
                outcome: "success",
                created_at: "2026-09-25T08:30:00Z",
                updated_at: "2026-09-25T08:30:00Z"
              })
            ),
            page,
            page_size: pageSize,
            total_pages: totalPages,
            total_count: total
          },
          response: new Response("{}")
        });
      }
      return Promise.resolve({
        data: path.endsWith("retention-policy")
          ? { retention_days: 365, purge_count: 0 }
          : { categories: [], actions: [] },
        response: new Response("{}")
      });
    }
  }
}));

import { AuditPage } from "./audit-page";

// Radix Select scrolls its selected option into view; jsdom has no layout.
beforeAll(() => {
  Element.prototype.scrollIntoView = () => {};
});
beforeEach(() => {
  state.failLogs = false;
  state.failAfterReason = false;
  state.logsStatus = 500;
  state.exportStarts = false;
  state.exports = [];
  state.exportStatus = null;
  state.heldList = null;
  state.requested = [];
  state.searches = [];
  state.total = 1;
  state.fullPageSize = null;
  state.pages = [];
  window.history.replaceState(null, "", "/admin/audit");
});
afterEach(cleanup);

describe("AuditPage", () => {
  it("keeps the keyboard's place at the last page and the first, and says which page it is", async () => {
    state.total = 150;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    const pages = within(await screen.findByRole("navigation", { name: "Sidnumrering" }));
    expect(screen.getByText("Sida 1 / 2 · 150")).toBeTruthy();
    const next = pages.getByRole("button", { name: "Gå till nästa sida" });
    const previous = pages.getByRole("button", { name: "Gå till föregående sida" });
    const said = recordAnnouncements();

    next.focus();
    fireEvent.click(next);
    await waitFor(() => expect(state.pages.at(-1)).toBe(2));
    expect(await screen.findByText("Sida 2 / 2 · 150")).toBeTruthy();
    expect(next.getAttribute("aria-disabled")).toBe("true");
    expect(document.activeElement).toBe(next);
    await flushAnnouncements();
    expect(said).toContain("Sida 2 av 2");
    fireEvent.click(next);
    expect(window.location.search).toBe("?page=2");

    previous.focus();
    fireEvent.click(previous);
    expect(await screen.findByText("Sida 1 / 2 · 150")).toBeTruthy();
    expect(previous.getAttribute("aria-disabled")).toBe("true");
    expect(document.activeElement).toBe(previous);
  });

  it("says which page is in view while another one loads, and counts every press", async () => {
    state.total = 250;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    const next = await screen.findByRole("button", { name: "Gå till nästa sida" });
    let deliver!: () => void;
    state.heldList = new Promise((resolve) => (deliver = resolve));
    next.focus();
    fireEvent.click(next);
    await waitFor(() => expect(state.pages.at(-1)).toBe(2));
    fireEvent.click(next);
    await waitFor(() => expect(state.pages.at(-1)).toBe(3));

    expect(screen.getByText(/skapades \(sida 1\)/)).toBeTruthy();
    expect(screen.getByText("Sida 1 / 3 · 250")).toBeTruthy();

    deliver();
    expect(await screen.findByText(/skapades \(sida 3\)/)).toBeTruthy();
    expect(screen.getByText("Sida 3 / 3 · 250")).toBeTruthy();
    expect(next.getAttribute("aria-disabled")).toBe("true");
    expect(document.activeElement).toBe(next);
  });

  it("keeps the pager, and the keyboard's place, when a page cannot be read", async () => {
    state.total = 150;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    const next = await screen.findByRole("button", { name: "Gå till nästa sida" });
    state.failLogs = true;
    next.focus();
    fireEvent.click(next);
    await screen.findByRole("button", { name: "Försök igen" });
    expect(document.activeElement).toBe(next);
    expect(screen.getByText("Sida 2 / 2 · 150")).toBeTruthy();

    // The way back leads to the page that could be read.
    fireEvent.click(screen.getByRole("button", { name: "Gå till föregående sida" }));
    expect(await screen.findByText(/skapades \(sida 1\)/)).toBeTruthy();
    expect(screen.getByText("Sida 1 / 2 · 150")).toBeTruthy();
  });

  it("keeps the pager without a conflicting total when the cached log page is too long", async () => {
    state.total = 7;
    state.fullPageSize = 3;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    const next = await screen.findByRole("button", { name: "Gå till nästa sida" });
    fireEvent.click(next);
    await screen.findByText("Sida 2 / 3 · 7");

    // Retention removed three entries. Page three is gone and page two has just one left.
    state.total = 4;
    const third = Promise.withResolvers<void>();
    state.heldList = third.promise;
    fireEvent.click(next);
    await waitFor(() => expect(state.pages).toEqual([1, 2, 3]));
    const refresh = Promise.withResolvers<void>();
    state.heldList = refresh.promise;
    third.resolve();
    await waitFor(() => expect(state.pages).toEqual([1, 2, 3, 2]));
    function expectCachedLogs() {
      expect(screen.getAllByText(/skapades \(sida 2\)/)).toHaveLength(3);
      expect(screen.getByText("Sida 2 / 2")).toBeTruthy();
      expect(screen.getByRole("button", { name: "Gå till föregående sida" })).toBeTruthy();
    }
    expectCachedLogs();
    refresh.reject(new Error("offline"));
    const retry = await screen.findByRole("button", { name: /^Försök igen/ });
    expectCachedLogs();
    state.heldList = null;
    fireEvent.click(retry);
    await screen.findByText("Sida 2 / 2 · 4");
    expect(screen.getAllByText(/skapades \(sida 2\)/)).toHaveLength(1);
  });

  it("offers no pages of another list until that list has been read", async () => {
    state.total = 250;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("button", { name: "Gå till nästa sida" });
    let deliver!: () => void;
    state.heldList = new Promise((resolve) => (deliver = resolve));
    act(() => replaceUrl("/admin/audit?actions=user_created"));
    await waitFor(() => expect(state.pages).toEqual([1, 1]));
    // The entries of the list before are in view meanwhile: how many they are says nothing here.
    expect(screen.getByText(/skapades \(sida 1\)/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Gå till nästa sida" })).toBeNull();
    deliver();
    expect(await screen.findByRole("button", { name: "Gå till nästa sida" })).toBeTruthy();
    expect(screen.getByText("Sida 1 / 3 · 250")).toBeTruthy();
  });

  it("shows the last page for an address past the end", async () => {
    state.total = 150;
    window.history.replaceState(null, "", "/admin/audit?page=9");
    renderInApp(<AuditPage />, { route: "/admin/audit?page=9" });
    let release = () => {};
    state.heldList = new Promise((resolve) => (release = resolve));
    await waitFor(() => expect(state.pages).toEqual([9, 2]));
    // Page nine has no entries, which says nothing about the log.
    expect(screen.queryByText("Inga granskningsloggar hittades")).toBeNull();
    expect(screen.getByText("Laddar...")).toBeTruthy();
    release();
    expect(await screen.findByText(/skapades \(sida 2\)/)).toBeTruthy();
    expect(screen.getByText("Sida 2 / 2 · 150")).toBeTruthy();
    expect(window.location.search).toBe("?page=2");
  });

  it("reads a page that was past the end again once the log has grown to it", async () => {
    state.total = 100;
    window.history.replaceState(null, "", "/admin/audit?page=2");
    renderInApp(<AuditPage />, { route: "/admin/audit?page=2" });
    // Opening the log is an entry of its own, which the next answer counts.
    state.total = 101;
    expect(await screen.findByText("Sida 1 / 2 · 101")).toBeTruthy();
    expect(state.pages).toEqual([2, 1]);

    fireEvent.click(screen.getByRole("button", { name: "Gå till nästa sida" }));
    expect(await screen.findByText(/skapades \(sida 2\)/)).toBeTruthy();
    expect(state.pages).toEqual([2, 1, 2]);
    expect(screen.getByText("Sida 2 / 2 · 101")).toBeTruthy();
  });

  it("does not offer a page again that has just been found to be gone", async () => {
    state.total = 101;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    const next = await screen.findByRole("button", { name: "Gå till nästa sida" });
    // The oldest entry is removed while the first page is in view.
    state.total = 100;
    next.focus();
    fireEvent.click(next);
    await waitFor(() => expect(state.pages).toEqual([1, 2]));
    await waitFor(() => expect(window.location.search).toBe(""));
    expect(await screen.findByText(/skapades \(sida 1\)/)).toBeTruthy();
    // The first page is shown as it was read before that, but it is the only one now.
    expect(screen.queryByRole("navigation", { name: "Sidnumrering" })).toBeNull();
    await waitFor(() =>
      expect(document.activeElement?.contains(screen.getByRole("table"))).toBe(true)
    );
    expect(document.activeElement).not.toBe(document.body);
  });

  it("keeps the raw search draft when its trimmed value commits", async () => {
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("table", { name: "Granskningsloggar" });
    const search = screen.getByRole("textbox", { name: "Sök" });
    vi.useFakeTimers();
    try {
      fireEvent.change(search, { target: { value: "Anna " } });
      act(() => vi.advanceTimersByTime(300));
      expect(window.location.search).toBe("?search=Anna");
      expect(search).toHaveProperty("value", "Anna ");
      fireEvent.change(search, { target: { value: `${(search as HTMLInputElement).value}Lind` } });
      act(() => vi.advanceTimersByTime(300));
      expect(search).toHaveProperty("value", "Anna Lind");
      expect(new URLSearchParams(window.location.search).get("search")).toBe("Anna Lind");
    } finally {
      vi.useRealTimers();
    }
  });

  it("follows external filters and discards a pending search draft", async () => {
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("table", { name: "Granskningsloggar" });
    const search = screen.getByRole("textbox", { name: "Sök" });
    vi.useFakeTimers();
    try {
      fireEvent.change(search, { target: { value: "utkast" } });
      act(() => replaceUrl("/admin/audit?page=3&search=återställd&actions=user_created"));
      expect(search).toHaveProperty("value", "återställd");
      act(() => vi.advanceTimersByTime(300));
      expect(window.location.search).toBe(
        "?page=3&search=%C3%A5terst%C3%A4lld&actions=user_created"
      );
      expect(state.searches.at(-1)).toBe("återställd");
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows skeleton rows while the logs load, then the table and retention policy", async () => {
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    // Astryx controls carry their own (idle) live regions; the skeleton is the busy one.
    expect(
      screen.getAllByRole("status").some((region) => region.getAttribute("aria-busy") === "true")
    ).toBe(true);

    expect(await screen.findByRole("table", { name: "Granskningsloggar" })).toBeTruthy();
    expect(await screen.findByText("Gallringspolicy")).toBeTruthy();
    expect(state.requested).toContain("/api/v1/audit/retention-policy");
  });

  it("returns an expired audit access session to the justification form", async () => {
    state.failLogs = true;
    state.logsStatus = 401;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    expect(await screen.findByRole("button", { name: "Få åtkomst till loggar" })).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("hides previously loaded records when an audit session expires during refresh", async () => {
    const { queryClient } = renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("table");
    state.failLogs = true;
    state.logsStatus = 401;
    await act(() => queryClient.invalidateQueries({ queryKey: ["audit-logs"] }));
    await screen.findByRole("button", { name: "Få åtkomst till loggar" });
    expect(screen.queryByRole("table")).toBeNull();
  });

  it.each([
    ["before an export", false],
    ["while an export runs", true]
  ])("asks for a new reason when the audit session has ended %s", async (_when, exportStarts) => {
    state.exportStarts = exportStarts;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("table");
    fireEvent.click(screen.getByRole("button", { name: "Exportera till CSV" }));
    state.failLogs = true;
    state.logsStatus = 401;
    fireEvent.click(await screen.findByRole("button", { name: "Exportera" }));
    const heading = await screen.findByRole("heading", {
      name: "Åtkomst till granskningsloggar krävs"
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(heading));
  });

  /** Fill in the gate and send it from its button, as a keyboard does. */
  async function giveReason() {
    const reason = await screen.findByRole("combobox", { name: "Åtkomstskäl" });
    fireEvent.keyDown(reason, { key: "Enter" });
    fireEvent.click(await screen.findByRole("option", { name: "Säkerhetsutredning" }));
    fireEvent.change(screen.getByLabelText("Detaljerad motivering"), {
      target: { value: "Undersöker en testhändelse" }
    });
    const submit = screen.getByRole("button", { name: "Få åtkomst till loggar" });
    submit.focus();
    fireEvent.click(submit);
  }

  it.each([
    ["opens", 200],
    ["cannot be read", 500]
  ])("moves focus to the page's heading when the log %s after the gate", async (_how, status) => {
    state.failLogs = true;
    state.logsStatus = 401;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("button", { name: "Få åtkomst till loggar" });
    // What the page opened with leaves focus alone.
    expect(document.activeElement).toBe(document.body);
    if (status === 500) {
      state.failAfterReason = true;
      state.logsStatus = 500;
    }
    await giveReason();
    if (status === 200) await screen.findByRole("table");
    else await screen.findByText("Innehållet kunde inte hämtas");
    const heading = screen.getByRole("heading", { name: "Granskningsloggar", level: 1 });
    await waitFor(() => expect(document.activeElement).toBe(heading));
  });

  it("returns to the export that was running once a new reason is given", async () => {
    state.exportStarts = true;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("table");
    fireEvent.click(screen.getByRole("button", { name: "Exportera till CSV" }));
    state.failLogs = true;
    state.logsStatus = 401;
    fireEvent.click(await screen.findByRole("button", { name: "Exportera" }));

    await screen.findByRole("combobox", { name: "Åtkomstskäl" });
    state.exportStatus = { job_id: "job-1", status: "completed", progress: 100 };
    await giveReason();

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("button", { name: "Ladda ner" })).toBeTruthy();
    expect(state.exports).toHaveLength(1);
    expect(document.activeElement).toBe(within(dialog).getByRole("heading", { name: "Exportera" }));

    // The button that opened it went with the first log; its successor has focus.
    fireEvent.click(within(dialog).getAllByRole("button", { name: "Stäng" })[0]!);
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("button", { name: "Exportera till CSV" })
      )
    );
  });

  it("starts an export only once the list shows the filters it is made with", async () => {
    state.exportStarts = true;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("table");
    let answer = () => {};
    state.heldList = new Promise((resolve) => (answer = resolve));
    act(() => replaceUrl("/admin/audit?search=faktura"));
    fireEvent.click(screen.getByRole("button", { name: "Exportera till CSV" }));
    const start = await screen.findByRole("button", { name: "Exportera" });
    expect(start.getAttribute("aria-busy")).toBe("true");
    fireEvent.click(start);
    expect(state.exports).toEqual([]);

    await act(async () => answer());
    await waitFor(() => expect(start.getAttribute("aria-busy")).toBeNull());
    fireEvent.click(start);
    await waitFor(() =>
      expect(state.exports).toEqual([expect.objectContaining({ search: "faktura" })])
    );
  });

  it("waits for a typed search before exporting, even before the URL changes", async () => {
    state.exportStarts = true;
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("table");
    vi.useFakeTimers();
    try {
      fireEvent.change(screen.getByRole("textbox", { name: "Sök" }), {
        target: { value: "  Anna " }
      });
      fireEvent.click(screen.getByRole("button", { name: "Exportera till CSV" }));
      const start = screen.getByRole("button", { name: "Exportera" });
      expect(start.getAttribute("aria-busy")).toBe("true");
      fireEvent.click(start);
      act(() => vi.advanceTimersByTime(300));
    } finally {
      vi.useRealTimers();
    }

    const start = screen.getByRole("button", { name: "Exportera" });
    await waitFor(() => expect(start.getAttribute("aria-busy")).toBeNull());
    expect(state.exports).toEqual([]);
    fireEvent.click(start);
    await waitFor(() =>
      expect(state.exports).toEqual([expect.objectContaining({ search: "Anna" })])
    );
  });

  it("does not export all logs when a short search is visible", async () => {
    renderInApp(<AuditPage />, { route: "/admin/audit?search=AI" });
    await screen.findByRole("table");
    const search = screen.getByRole("textbox", { name: "Sök", description: /minst 3 tecken/ });
    expect(search.getAttribute("aria-invalid")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Exportera till CSV" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText(/minst 3 tecken/)).toBeTruthy();
    expect(dialog.queryByRole("button", { name: "Exportera" })).toBeNull();
    expect(state.exports).toEqual([]);
  });

  it("does not export an unfiltered list if clearing a search fails", async () => {
    renderInApp(<AuditPage />, { route: "/admin/audit?search=anna" });
    await screen.findByRole("table");
    state.failLogs = true;
    let answer = () => {};
    state.heldList = new Promise((resolve) => (answer = resolve));
    fireEvent.change(screen.getByRole("textbox", { name: "Sök" }), { target: { value: "" } });
    expect(screen.getByRole("table").textContent).toContain("anna.lind");
    fireEvent.click(screen.getByRole("button", { name: "Exportera till CSV" }));
    const dialog = within(await screen.findByRole("dialog"));
    const start = dialog.getByRole("button", { name: "Exportera" });
    expect(start.getAttribute("aria-busy")).toBe("true");
    fireEvent.click(start);
    await act(async () => answer());
    await dialog.findByText(/Det gick inte att ladda granskningsloggar/);
    expect(dialog.queryByRole("button", { name: "Exportera" })).toBeNull();
    expect(state.exports).toEqual([]);
  });

  it("opens config from the URL, preserves filters when switching and follows history", async () => {
    window.history.replaceState(null, "", "/admin/audit?tab=config&search=invoice");
    renderInApp(<AuditPage />, { route: "/admin/audit?tab=config&search=invoice" });
    expect(screen.getByRole("tab", { name: "Kategorier" }).getAttribute("aria-selected")).toBe(
      "true"
    );
    expect(screen.queryByRole("table")).toBeNull();
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Granskningsloggar" }), {
      button: 0,
      ctrlKey: false
    });
    await screen.findByRole("table");
    expect(new URLSearchParams(window.location.search).get("search")).toBe("invoice");
    expect(new URLSearchParams(window.location.search).get("tab")).toBeNull();
    act(() => window.history.back());
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Kategorier" }).getAttribute("aria-selected")).toBe(
        "true"
      )
    );
    act(() => window.history.forward());
    await screen.findByRole("table");
  });

  it("shows the shared error state and loads the logs again on retry", async () => {
    state.failLogs = true;
    renderInApp(<AuditPage />, { route: "/admin/audit" });

    expect(await screen.findByText("Innehållet kunde inte hämtas")).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();

    state.failLogs = false;
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await waitFor(() =>
      expect(screen.getByRole("table", { name: "Granskningsloggar" })).toBeTruthy()
    );
  });

  it("searches again for a search restored right after clearing it", async () => {
    renderInApp(<AuditPage />, { route: "/admin/audit" });
    await screen.findByRole("table", { name: "Granskningsloggar" });
    const search = screen.getByRole("textbox", { name: "Sök" });

    vi.useFakeTimers();
    try {
      fireEvent.change(search, { target: { value: "abc" } });
      act(() => vi.advanceTimersByTime(300));
      expect(window.location.search).toBe("?search=abc");

      // Clearing applies at once; typing the same search back applies again.
      fireEvent.change(search, { target: { value: "" } });
      expect(window.location.search).toBe("");
      fireEvent.change(search, { target: { value: "abc" } });
      act(() => vi.advanceTimersByTime(300));
      expect(window.location.search).toBe("?search=abc");
      expect(state.searches.at(-1)).toBe("abc");
    } finally {
      vi.useRealTimers();
    }
  });
});
