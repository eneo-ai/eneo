// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNameToHoldVisibleText, expectNoAxeViolations } from "@/test/axe";
import { renderInApp, testAppContext } from "@/test/render";

type Run = Record<string, unknown>;

const run = (overrides: Run = {}): Run => ({
  id: "run-1",
  status: "complete",
  phase: "terminal",
  outcome: "partial",
  origin: "scheduled",
  pages_crawled: 40,
  pages_unchanged: 5,
  files_downloaded: 2,
  files_unchanged: 0,
  pages_failed: 3,
  files_failed: 0,
  failure_summary: { http_404: 3 },
  failure_code: "processing_failed",
  failure_detail: null,
  result_location: null,
  created_at: "2026-09-25T08:00:00Z",
  finished_at: "2026-09-25T08:10:00Z",
  cancel_requested_at: null,
  attempt_count: 1,
  ...overrides
});

const overview = () => ({
  as_of: "2026-09-25T09:00:00Z",
  summary: { ongoing: 2, queued: 1, issues: 4 },
  calendar: {
    time_zone: "Europe/Stockholm",
    today: { date: "2026-09-25", completed: 7, partial: 2, failed: 1, cancelled: 0 },
    yesterday: { date: "2026-09-24", completed: 9, partial: 0, failed: 0, cancelled: 1 }
  },
  items: [
    {
      run: run(),
      website_id: "website-1",
      website_name: "Intranätet",
      website_url: "https://intranet.example.se",
      space_name: "HR",
      started_at: "2026-09-25T08:01:00Z",
      last_indexed_at: "2026-09-25T08:10:00Z"
    }
  ],
  next_cursor: null,
  scheduler: {
    status: "degraded",
    ran_at: "2026-09-25T08:00:00Z",
    stale_after_minutes: 65,
    due: 3,
    admitted: 2,
    failed: 1
  }
});

const schedule = () => ({
  as_of: "2026-09-25T09:00:00Z",
  total_count: 1,
  next_cursor: null,
  items: [
    {
      website_id: "website-1",
      website_name: "Intranätet",
      website_url: "https://intranet.example.se",
      space_id: "space-1",
      space_name: "HR",
      update_interval: "daily",
      last_crawled_at: "2026-09-25T08:00:00Z",
      last_indexed_at: "2026-09-25T08:10:00Z",
      consecutive_failures: 0,
      next_retry_at: null,
      auto_disabled: false,
      latest_run: run(),
      active_run_id: null,
      interval_due_at: "2026-09-26T08:00:00Z",
      next_due_at: "2026-09-26T08:00:00Z",
      schedule_state: "due",
      blocked_until: null
    }
  ]
});

const details = (id = "run-1") => ({
  run: run({ id }),
  website_id: id === "run-1" ? "website-1" : "website-2",
  website_name: id === "run-1" ? "Intranätet" : "Diariet",
  website_url: "https://intranet.example.se",
  space_name: "HR",
  space_id: "space-1",
  started_at: "2026-09-25T08:01:00Z",
  last_indexed_at: "2026-09-25T08:10:00Z",
  owner: { id: "u1", username: "Anna Lind", email: "anna.lind@example.se" },
  initiated_by: null,
  indexed_size: 2_500_000,
  stored_resources: 45,
  update_interval: "daily",
  next_retry_at: null,
  consecutive_failures: 0,
  active_run: null,
  latest_run: run()
});

const state = vi.hoisted(() => ({
  requests: [] as { path: string; query: Record<string, unknown> | undefined }[],
  posted: [] as string[],
  /**
   * Replaces the overview response; `null` leaves the request pending. A
   * promise answers when it settles, and fails the read when it rejects.
   */
  overview: undefined as (() => unknown) | null | undefined,
  /** Replaces the scheduled websites, as the overview above. */
  schedule: undefined as (() => unknown) | undefined,
  /** Replaces the crawl history of a website, as the overview above. */
  history: undefined as ((cursor: unknown) => unknown) | undefined
}));

vi.mock("@/lib/api/browser", () => ({
  browserApi: {
    GET: (
      path: string,
      options?: { params?: { query?: Record<string, unknown>; path?: { id: string } } }
    ) => {
      state.requests.push({ path, query: options?.params?.query });
      if (path === "/api/v1/admin/crawler/" && state.overview === null) {
        return new Promise(() => {});
      }
      const data =
        path === "/api/v1/admin/crawler/"
          ? (state.overview ?? overview)()
          : path === "/api/v1/admin/crawler/websites/"
            ? (state.schedule ?? schedule)()
            : path === "/api/v1/admin/crawler/runs/{id}/"
              ? details(options?.params?.path?.id)
              : path === "/api/v1/admin/crawler/websites/{id}/runs/"
                ? (state.history?.(options?.params?.query?.cursor) ?? {
                    items: [run()],
                    total_count: 1,
                    next_cursor: null
                  })
                : path === "/api/v1/admin/crawler/websites/{id}/matches/"
                  ? { items: [], next_cursor: null }
                  : {
                      items: [],
                      total_count: 0,
                      next_cursor: null,
                      details_available: true,
                      run: run()
                    };
      return Promise.resolve(data).then((data) => ({ data, response: new Response("{}") }));
    },
    POST: (path: string) => {
      state.posted.push(path);
      return Promise.resolve({
        data: run({ id: "run-2", phase: "queued", outcome: null, status: "queued" }),
        response: new Response("{}")
      });
    }
  }
}));

import { CrawlerPage } from "./crawler-page";

afterEach(() => {
  cleanup();
  vi.unstubAllEnvs();
  state.requests = [];
  state.posted = [];
  state.overview = undefined;
  state.schedule = undefined;
  state.history = undefined;
});

const show = () =>
  renderInApp(<CrawlerPage />, { appContext: testAppContext({ permissions: ["admin"] }) });

const lastOverviewQuery = () =>
  state.requests.filter((request) => request.path === "/api/v1/admin/crawler/").at(-1)?.query;

describe("CrawlerPage", () => {
  it("labels each day card with its own calendar day, west of UTC too", async () => {
    vi.stubEnv("TZ", "America/Los_Angeles");
    show();
    const today = await screen.findByRole("group", { name: "Idag" });
    expect(within(today).getByText("25 september")).toBeTruthy();
    const yesterday = screen.getByRole("group", { name: "Igår" });
    expect(within(yesterday).getByText("24 september")).toBeTruthy();
  });

  it("shows skeletons, never dashes, while the overview loads", () => {
    state.overview = null;
    show();
    // Astryx controls carry their own (idle) live regions; the skeleton is the busy one.
    expect(
      screen.getAllByRole("status").some((region) => region.getAttribute("aria-busy") === "true")
    ).toBe(true);
    expect(screen.queryByText("—")).toBeNull();
    expect(screen.queryByRole("group", { name: "Idag" })).toBeNull();
  });

  it("keeps the tabs and filters back until the overview arrives above them", async () => {
    let answer!: (data: unknown) => void;
    const answered = new Promise((resolve) => (answer = resolve));
    state.overview = () => answered;
    show();
    await waitFor(() => expect(lastOverviewQuery()).toBeDefined());
    expect(screen.queryByRole("tablist")).toBeNull();
    expect(screen.queryByRole("button", { name: "Sök" })).toBeNull();

    answer(overview());
    expect(await screen.findByRole("tablist", { name: "Crawler" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "Schemaläggare" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "Idag" })).toBeTruthy();
  });

  it("shows the tabs with a failed first read's error, and keeps them while another view loads", async () => {
    state.overview = () => Promise.reject(new Error("unavailable"));
    show();
    expect(await screen.findByText("Kunde inte hämta crawleröversikten.")).toBeTruthy();
    const tabs = screen.getByRole("tablist", { name: "Crawler" });

    state.overview = null;
    fireEvent.click(within(tabs).getByRole("tab", { name: "Schema" }));
    await waitFor(() => expect(lastOverviewQuery()).toMatchObject({ view: "all", limit: 1 }));
    expect(screen.getByRole("tab", { name: "Schema" }).getAttribute("aria-selected")).toBe("true");
  });

  it("says that a view is empty only once it has been read", async () => {
    state.overview = () => ({ ...overview(), items: [] });
    show();
    expect(await screen.findByText(/^Inga pågående körningar eller avslutade/)).toBeTruthy();

    let answer!: (data: unknown) => void;
    const answered = new Promise((resolve) => (answer = resolve));
    state.overview = () => answered;
    fireEvent.click(screen.getByRole("tab", { name: "Pågående" }));
    await waitFor(() => expect(lastOverviewQuery()).toMatchObject({ view: "active" }));
    expect(screen.queryByText("Inga aktiva körningar")).toBeNull();
    // What stands above the list stays.
    expect(screen.getByRole("group", { name: "Idag" })).toBeTruthy();

    answer({ ...overview(), items: [] });
    expect(await screen.findByText("Inga aktiva körningar")).toBeTruthy();
  });

  it("replaces the day cards with an empty state that leads to the websites when nothing has run", async () => {
    state.overview = () => ({
      ...overview(),
      summary: { ongoing: 0, queued: 0, issues: 0 },
      calendar: {
        time_zone: "Europe/Stockholm",
        today: { date: "2026-09-25", completed: 0, partial: 0, failed: 0, cancelled: 0 },
        yesterday: { date: "2026-09-24", completed: 0, partial: 0, failed: 0, cancelled: 0 }
      },
      items: []
    });
    const { container } = show();

    expect(await screen.findByRole("heading", { name: "Inga körningar ännu" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Gå till webbplatser" }).getAttribute("href")).toBe(
      "/spaces/organization/knowledge?tab=websites"
    );
    expect(screen.queryByRole("group", { name: "Idag" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Igår" })).toBeNull();
    expect(screen.queryByText("—")).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("shows the summary, the scheduler's health, the day cards and the runs", async () => {
    const { container } = show();

    expect(screen.getByRole("heading", { level: 1, name: "Crawler" })).toBeTruthy();
    const scheduler = await screen.findByRole("group", { name: "Schemaläggare" });
    expect(within(scheduler).getByText("Delvis fel")).toBeTruthy();
    expect(within(scheduler).getByText("Att köra 3 · Startade 2 · Misslyckade 1")).toBeTruthy();
    expect(
      screen.getByText(
        "Några schemalagda körningar kunde inte startas. Se felen per webbplats i arbetarloggen."
      )
    ).toBeTruthy();

    const today = screen.getByRole("group", { name: "Idag" });
    expect(within(today).getByRole("button", { name: "7 Klara, Idag" })).toBeTruthy();
    // Each day card is named by what it shows, then its day (2.5.3). ToggleButton repeats its
    // content in an aria-hidden copy that only reserves the pressed width (hidden in a browser).
    for (const day of ["Idag", "Igår"]) {
      for (const card of within(screen.getByRole("group", { name: day })).getAllByRole("button")) {
        const shown = card.cloneNode(true) as Element;
        shown.querySelectorAll("[aria-hidden=true]").forEach((copy) => copy.remove());
        expectNameToHoldVisibleText(shown, card.getAttribute("aria-label") ?? "");
      }
    }

    // Label in name (2.5.3): what the button shows leads its accessible name, so a person
    // who says what they see can press it.
    const issues = screen.getByRole("button", { name: /^Fel och varningar · Senaste dygnet 4\./ });
    expect(issues.textContent).toContain("Fel och varningar · Senaste dygnet 4");

    const table = screen.getByRole("table", { name: "Alla" });
    const row = within(table).getAllByRole("row")[1]!;
    expect(within(row).getByRole("button", { name: "Intranätet" })).toBeTruthy();
    expect(within(row).getByText("HR")).toBeTruthy();
    expect(within(row).getByText("Delvis klar")).toBeTruthy();
    // The run's counts, with the failed pages as plain numbers (no link for admins here).
    expect(within(row).getByRole("table", { name: "Resultat för denna körning" })).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  it("filters the finished runs by a day card and clears the filters again", async () => {
    show();
    // The cards wait for the overview before they can be pressed.
    await screen.findByRole("table", { name: "Alla" });
    const card = screen.getByRole("button", { name: /^\d+ Misslyckade, Igår$/ });
    fireEvent.click(card);

    await waitFor(() =>
      expect(lastOverviewQuery()).toMatchObject({
        view: "recent",
        period: "yesterday",
        status: "unsuccessful"
      })
    );
    expect(card.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("tab", { name: "Avslutade" }).getAttribute("aria-selected")).toBe(
      "true"
    );

    fireEvent.click(screen.getByRole("button", { name: "Rensa filter" }));
    await waitFor(() =>
      expect(lastOverviewQuery()).toMatchObject({ view: "recent", status: undefined })
    );
  });

  it("lists the scheduled websites under the Schema tab, sorted by the server", async () => {
    show();
    fireEvent.click(await screen.findByRole("tab", { name: "Schema" }));

    const table = await screen.findByRole("table", { name: "Schemalagda webbplatser" });
    const row = within(table).getAllByRole("row")[1]!;
    expect(within(row).getByText("Dagligen")).toBeTruthy();
    expect(within(row).getByText("Dags att köra")).toBeTruthy();
    expect(screen.getByText("1 schemalagda webbplatser", { exact: false })).toBeTruthy();

    fireEvent.click(within(table).getByRole("button", { name: "Webbplats" }));
    await waitFor(() =>
      expect(
        state.requests
          .filter((request) => request.path === "/api/v1/admin/crawler/websites/")
          .at(-1)?.query
      ).toMatchObject({ sort: "url" })
    );
  });

  describe("the figures above the scheduled websites, which are read on their own", () => {
    const away = () => Promise.reject(new Error("away"));
    const OLD = "Kunde inte uppdatera översikten. Senast hämtade uppgifter visas.";
    const NONE = "Kunde inte hämta crawleröversikten.";
    const websites = () => screen.findByRole("table", { name: "Schemalagda webbplatser" });
    const openSchedule = () => fireEvent.click(screen.getByRole("tab", { name: "Schema" }));
    const listReads = () =>
      state.requests.filter((request) => request.path === "/api/v1/admin/crawler/websites/").length;
    const allIsWell = () => ({
      ...overview(),
      scheduler: { ...overview().scheduler, status: "ok", failed: 0 }
    });

    it("says that they are old until they have been read again", async () => {
      state.overview = allIsWell;
      show();
      expect(await screen.findByText("Fungerar")).toBeTruthy();

      state.overview = away;
      openSchedule();
      expect(await websites()).toBeTruthy();
      expect(await screen.findByText(OLD)).toBeTruthy();
      expect(screen.getByText(/Senast hämtat/)).toBeTruthy();

      state.overview = overview;
      const readBefore = listReads();
      fireEvent.click(screen.getByRole("button", { name: /^Försök igen/ }));
      expect(await screen.findByText("Delvis fel")).toBeTruthy();
      expect(screen.queryByText(OLD)).toBeNull();
      expect(await websites()).toBeTruthy();
      // Only what had failed was read again.
      expect(listReads()).toBe(readBefore);
    });

    it("tells of them and of the list in one place, and tries both again", async () => {
      show();
      expect(await screen.findByText("Delvis fel")).toBeTruthy();
      state.overview = away;
      state.schedule = away;
      openSchedule();
      expect(await screen.findByText(NONE)).toBeTruthy();
      const retry = screen.getByRole("button", { name: /^Försök igen/ });

      state.overview = allIsWell;
      state.schedule = undefined;
      fireEvent.click(retry);
      expect(await websites()).toBeTruthy();
      expect(await screen.findByText("Fungerar")).toBeTruthy();
      expect(screen.queryByText(NONE)).toBeNull();
      expect(retry.isConnected).toBe(false);
    });

    it("does not call them old when there are none", async () => {
      state.overview = away;
      show();
      await screen.findByText(NONE);
      openSchedule();
      expect(await websites()).toBeTruthy();
      expect(await screen.findByText(NONE)).toBeTruthy();
      expect(screen.queryByText(OLD)).toBeNull();
      expect(screen.queryByText(/Senast hämtat/)).toBeNull();
    });
  });

  it("opens a run's details, with the source and a confirmed re-run", async () => {
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Intranätet" }));

    const dialog = await screen.findByRole("dialog", { name: "Intranätet" });
    expect(await within(dialog).findByText(/Begärd av: Startad enligt schema/)).toBeTruthy();
    // The failures of the run come from the admin endpoint.
    await waitFor(() =>
      expect(
        state.requests.some((r) => r.path === "/api/v1/admin/crawler/runs/{id}/failures/")
      ).toBe(true)
    );

    fireEvent.click(within(dialog).getByRole("tab", { name: "Källa" }));
    expect(within(dialog).getByText("Ägande yta")).toBeTruthy();
    expect(within(dialog).getByText("Anna Lind")).toBeTruthy();
    expect(within(dialog).getByText("45")).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("button", { name: "Försök köra igen" }));
    const confirm = await screen.findByRole("alertdialog", { name: "Försök köra igen" });
    expect(confirm.textContent).toContain("Kör Intranätet igen");
    fireEvent.click(within(confirm).getByRole("button", { name: "Försök köra igen" }));

    await waitFor(() => expect(state.posted).toEqual(["/api/v1/admin/crawler/websites/{id}/run/"]));
  });

  describe("turning the pages of its lists", () => {
    /** Two pages, and a way to hold back the next answer. */
    function twoPages<T>(page: (name: string) => T) {
      let held: Promise<unknown> = Promise.resolve();
      return {
        answer: (cursor: unknown) =>
          held.then(() => ({
            ...page(cursor ? "Sida två" : "Sida ett"),
            next_cursor: cursor ? null : "2"
          })),
        hold() {
          let release!: (value?: unknown) => void;
          held = new Promise((resolve) => (release = resolve));
          return release;
        }
      };
    }
    const button = (to: "nästa" | "föregående") =>
      screen.getByRole("button", { name: `Gå till ${to} sida` });

    it("keeps the pager and the keyboard's place while the first page is read again", async () => {
      const list = twoPages((name) => ({
        ...overview(),
        items: [{ ...overview().items[0], website_name: name }]
      }));
      state.overview = () => list.answer(lastOverviewQuery()?.cursor);
      const { queryClient } = show();
      await screen.findByRole("button", { name: "Sida ett" });
      fireEvent.click(button("nästa"));
      await screen.findByRole("button", { name: "Sida två" });
      queryClient.removeQueries({ type: "inactive" });

      const release = list.hold();
      const previous = button("föregående");
      previous.focus();
      fireEvent.click(previous);
      expect(previous.isConnected).toBe(true);
      expect(document.activeElement).toBe(previous);
      release();
      await screen.findByRole("button", { name: "Sida ett" });
      expect(document.activeElement).toBe(previous);
    });

    it("keeps the keyboard's place when a refresh leaves a single page", async () => {
      let isLong = true;
      state.overview = () => ({ ...overview(), next_cursor: isLong ? "2" : null });
      const { queryClient } = show();
      await screen.findByRole("button", { name: "Intranätet" });
      const next = button("nästa");
      next.focus();
      isLong = false;
      await act(() => queryClient.refetchQueries({ type: "active" }));
      await waitFor(() => expect(next.getAttribute("aria-disabled")).toBe("true"));
      expect(document.activeElement).toBe(next);
    });

    it("keeps a website's history and its pager in view while the next page loads", async () => {
      const history = twoPages((name) => ({ items: [run({ id: name })], total_count: 2 }));
      state.history = history.answer;
      show();
      fireEvent.click(await screen.findByRole("button", { name: "Intranätet" }));
      const dialog = await screen.findByRole("dialog", { name: "Intranätet" });
      fireEvent.click(await within(dialog).findByRole("tab", { name: "Historik" }));
      const next = await within(dialog).findByRole("button", { name: "Gå till nästa sida" });

      const release = history.hold();
      next.focus();
      fireEvent.click(next);
      expect(next.isConnected).toBe(true);
      expect(document.activeElement).toBe(next);
      expect(within(dialog).getByRole("table", { name: "Historik" })).toBeTruthy();
      release();
      await waitFor(() => expect(next.getAttribute("aria-disabled")).toBe("true"));
      expect(document.activeElement).toBe(next);
      expect(state.requests.at(-1)?.query?.cursor).toBe("2");
    });

    it("keeps the retry button of a page under the keyboard until the page has come", async () => {
      const history = twoPages((name) => ({ items: [run({ id: name })], total_count: 2 }));
      let answer: (cursor: unknown) => unknown = history.answer;
      state.history = (cursor) => answer(cursor);
      show();
      fireEvent.click(await screen.findByRole("button", { name: "Intranätet" }));
      const dialog = within(await screen.findByRole("dialog", { name: "Intranätet" }));
      fireEvent.click(await dialog.findByRole("tab", { name: "Historik" }));
      const next = await dialog.findByRole("button", { name: "Gå till nästa sida" });
      answer = () => Promise.reject(new Error("away"));
      fireEvent.click(next);
      const retry = await dialog.findByRole("button", { name: /^Försök igen/ });

      let fail!: () => void;
      answer = () => new Promise((_, reject) => (fail = () => reject(new Error("away"))));
      retry.focus();
      fireEvent.click(retry);
      await waitFor(() => expect(retry.getAttribute("aria-busy")).toBe("true"));
      expect(document.activeElement).toBe(retry);
      expect(dialog.queryByRole("table", { name: "Historik" })).toBeNull();
      fail();
      await waitFor(() => expect(retry.getAttribute("aria-busy")).toBeNull());
      expect(document.activeElement).toBe(retry);

      answer = history.answer;
      fireEvent.click(retry);
      expect(await dialog.findByRole("table", { name: "Historik" })).toBeTruthy();
      expect(retry.isConnected).toBe(false);
    });

    it("keeps the retry button of the crawler's own list too", async () => {
      const list = twoPages(overview);
      let answer: (cursor: unknown) => unknown = list.answer;
      state.overview = () => answer(lastOverviewQuery()?.cursor);
      show();
      await screen.findByRole("button", { name: "Intranätet" });
      answer = () => Promise.reject(new Error("away"));
      fireEvent.click(button("nästa"));
      const failure = await screen.findByText("Kunde inte hämta crawleröversikten.");
      const retry = screen.getByRole("button", { name: /^Försök igen/ });

      answer = () => new Promise(() => {});
      retry.focus();
      fireEvent.click(retry);
      await waitFor(() => expect(retry.getAttribute("aria-busy")).toBe("true"));
      expect(document.activeElement).toBe(retry);
      expect(failure.isConnected).toBe(true);
      expect(screen.queryByRole("button", { name: "Intranätet" })).toBeNull();
    });

    it("does not move the list while a page of it is tried again", async () => {
      const list = twoPages(overview);
      let answer: (cursor: unknown) => unknown = list.answer;
      state.overview = () => answer(lastOverviewQuery()?.cursor);
      show();
      const above = await screen.findByRole("group", { name: "Idag" });
      let fail!: () => void;
      const hold = () => new Promise((_, reject) => (fail = () => reject(new Error("away"))));
      answer = () => Promise.reject(new Error("away"));
      fireEvent.click(button("nästa"));
      const retry = await screen.findByRole("button", { name: /^Försök igen/ });
      expect(above.isConnected).toBe(true);

      answer = hold;
      fireEvent.click(retry);
      await waitFor(() => expect(retry.getAttribute("aria-busy")).toBe("true"));
      fail();
      await waitFor(() => expect(retry.getAttribute("aria-busy")).toBeNull());
      expect(above.isConnected).toBe(true);
    });

    it("does not push the retry button down when the first read is tried again", async () => {
      let answer: () => unknown = () => Promise.reject(new Error("away"));
      state.overview = () => answer();
      show();
      const retry = await screen.findByRole("button", { name: /^Försök igen/ });
      answer = () => new Promise(() => {});
      fireEvent.click(retry);
      await waitFor(() => expect(retry.getAttribute("aria-busy")).toBe("true"));
      expect(screen.queryByText("Laddar...")).toBeNull();
    });

    it("never shows one website's history under another's name", async () => {
      const [first] = overview().items;
      state.overview = () => ({
        ...overview(),
        items: [
          first,
          { ...first, run: run({ id: "run-2" }), website_id: "website-2", website_name: "Diariet" }
        ]
      });
      const history = twoPages(() => ({ items: [run()], total_count: 11 }));
      state.history = history.answer;
      show();
      const open = async (website: string) => {
        fireEvent.click(await screen.findByRole("button", { name: website }));
        const dialog = within(await screen.findByRole("dialog", { name: website }));
        await dialog.findByRole("tab", { name: "Historik" });
        return dialog;
      };
      const close = async (dialog: Awaited<ReturnType<typeof open>>) => {
        fireEvent.click(dialog.getByRole("button", { name: "Stäng" }));
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      };
      // The details of both have been read, so nothing but the history is waited for.
      await close(await open("Diariet"));
      const intranet = await open("Intranätet");
      fireEvent.click(intranet.getByRole("tab", { name: "Historik" }));
      expect(await intranet.findByRole("table", { name: "Historik" })).toBeTruthy();
      await close(intranet);

      const release = history.hold();
      const diary = await open("Diariet");
      expect(diary.getByRole("tab", { name: "Historik", selected: true })).toBeTruthy();
      expect(diary.queryByRole("table", { name: "Historik" })).toBeNull();
      release();
      expect(await diary.findByRole("table", { name: "Historik" })).toBeTruthy();
    });
  });

  it("leaves out the last run of a scheduler that never ran, and starts the issues link on the gutter", async () => {
    state.overview = () => ({
      ...overview(),
      scheduler: {
        status: "stale",
        ran_at: null,
        stale_after_minutes: 65,
        due: null,
        admitted: null,
        failed: null
      }
    });
    show();

    const scheduler = await screen.findByRole("group", { name: "Schemaläggare" });
    expect(within(scheduler).getByText("Har inte körts")).toBeTruthy();
    expect(within(scheduler).queryByText(/Senaste körning/)).toBeNull();
    // Wrapped under the counts on a phone, the ghost button's inset is pulled back to the gutter.
    const issues = screen.getByRole("button", { name: /^Fel och varningar · Senaste dygnet/ });
    expect(issues.closest('[class~="max-sm:-ms-3"]')).toBeTruthy();
  });
});
