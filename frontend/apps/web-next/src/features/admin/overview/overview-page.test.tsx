// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp, testAppContext, testQueryClient } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { clockIn } from "@/features/insights/statistics-day";

const api = vi.hoisted(() => ({ GET: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));

import { AdminOverviewPage } from "./overview-page";

const USERS = {
  items: [],
  metadata: {
    page: 1,
    page_size: 100,
    total_count: 42,
    total_pages: 1,
    has_next: false,
    has_previous: false,
    counts: { active: 42, inactive: 3 }
  }
};

const USAGE = {
  start_date: "2026-09-02T00:00:00Z",
  end_date: "2026-10-02T00:00:00Z",
  models: [
    {
      model_id: "m1",
      model_nickname: "Claude",
      input_token_usage: 1000,
      output_token_usage: 500,
      total_token_usage: 1500
    },
    {
      model_id: "m2",
      model_nickname: "GPT",
      input_token_usage: 200,
      output_token_usage: 300,
      total_token_usage: 500
    }
  ],
  total_input_token_usage: 1200,
  total_output_token_usage: 800,
  total_token_usage: 2000
};

const CRAWLER = {
  as_of: "2026-10-02T10:00:00Z",
  summary: { ongoing: 1, queued: 2, issues: 4 },
  calendar: { days: [] },
  items: [],
  next_cursor: null,
  scheduler: {
    status: "ok",
    ran_at: "2026-10-02T09:00:00Z",
    stale_after_minutes: 65,
    due: 1,
    admitted: 1,
    failed: 0
  }
};

/** Questions around noon where the installation is (`testAppContext`), `daysAgo` days back there. */
function questionsAt(daysAgo: number, count: number) {
  const today = clockIn("Europe/Stockholm")(new Date()).date;
  const at = new Date(`${today}T11:00:00Z`);
  at.setUTCDate(at.getUTCDate() - daysAgo);
  return { created_at: at.toISOString(), count };
}
const QUESTIONS = {
  assistants: [],
  sessions: [],
  questions: [questionsAt(0, 5), questionsAt(1, 2)]
};

const ACTIVITY = {
  active_assistant_count: 1,
  total_trackable_assistants: 1,
  active_assistant_pct: 100,
  active_user_count: 7
};

const MODELS = {
  completion_models: [
    {
      id: "m1",
      name: "mistral-large",
      nickname: "Mistral Large",
      is_deprecated: false,
      is_org_enabled: true,
      is_org_default: true,
      provider_id: "p1",
      security_classification: null,
      supported_model_kwargs: {}
    }
  ],
  embedding_models: [],
  transcription_models: [],
  image_models: []
};

const CAPABILITIES = {
  providers: {},
  default_fields: [{ name: "api_key", required: true, secret: true, in: "credentials" }]
};

const provider = (overrides: Record<string, unknown> = {}) => ({
  id: "p1",
  tenant_id: "t",
  name: "Mistral",
  provider_type: "mistral",
  config: {},
  is_active: true,
  masked_api_key: "...4f2a",
  key_expires_on: null,
  connection_check: { status: "ok", checked_at: "2026-10-22T13:40:00Z", error: null },
  connection_check_supported: true,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  ...overrides
});

/** A date `days` from the viewer's today, as an ISO date. */
function inDays(days: number) {
  const date = new Date();
  date.setDate(date.getDate() + days);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

type Responses = Record<string, unknown | (() => Promise<unknown>)>;

const ok = (data: unknown) => ({ data, error: undefined, response: new Response("{}") });
function answer(responses: Responses) {
  api.GET.mockImplementation((path: string) => {
    const response = responses[path];
    if (response === undefined) throw new Error(`Unexpected request: ${path}`);
    return typeof response === "function" ? response() : Promise.resolve(response);
  });
}

const PROVIDERS = "/api/v1/admin/model-providers/";

const ALL_OK: Responses = {
  "/api/v1/admin/users/": ok(USERS),
  "/api/v1/token-usage/": ok(USAGE),
  "/api/v1/admin/crawler/": ok(CRAWLER),
  "/api/v1/analysis/metadata-statistics/aggregated/": ok(QUESTIONS),
  "/api/v1/analysis/assistant-activity/": ok(ACTIVITY),
  "/api/v1/ai-models/": ok(MODELS),
  [PROVIDERS]: ok([provider()]),
  "/api/v1/admin/model-providers/capabilities/": ok(CAPABILITIES)
};

/** Nothing for an admin to act on: the crawler has no issues either. */
const HEALTHY: Responses = {
  ...ALL_OK,
  "/api/v1/admin/crawler/": ok({ ...CRAWLER, summary: { ongoing: 1, queued: 2, issues: 0 } })
};

function renderOverview({ insights = false, queryClient = testQueryClient() } = {}) {
  return renderInApp(<AdminOverviewPage />, {
    queryClient,
    appContext: testAppContext({ permissions: insights ? ["admin", "insights"] : ["admin"] })
  });
}

const region = (name: string | RegExp) => screen.getByRole("region", { name });

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("AdminOverviewPage", () => {
  it("shows one linked card per area once the data is in", async () => {
    answer(ALL_OK);
    const { container } = renderOverview({ insights: true });
    expect(screen.getByRole("heading", { level: 1, name: "Översikt" })).toBeTruthy();

    const users = region("Aktiva användare");
    const figure = await within(users).findByText("42");
    // Large and bold, but not a paragraph: axe takes a big bold <p> for a heading (p-as-heading).
    expect(figure.tagName).not.toBe("P");
    expect(within(users).getByText("3 inaktiva konton")).toBeTruthy();
    expect(within(users).getByRole("link", { name: "Visa användare" }).getAttribute("href")).toBe(
      "/admin/users"
    );
    // Who used Eneo in each of the last four weeks, one bar a week, read as "period: number".
    const weeks = await within(users).findByRole("list", {
      name: "Användare som använt Eneo, per vecka"
    });
    expect(within(weeks).getAllByRole("listitem")).toHaveLength(4);
    expect(within(weeks).getAllByText(/ till .+: 7$/)).toHaveLength(4);

    const questions = region("Frågor till assistenter senaste 7 dagarna");
    expect(await within(questions).findByText("7")).toBeTruthy();
    const days = within(questions).getByRole("list", { name: "Frågor per dag" });
    // Every day of the week has its bar, the days without questions too.
    expect(
      within(days)
        .getAllByRole("listitem")
        .map((day) => day.querySelector(".sr-only")?.textContent?.replace(/^.*: /, ""))
    ).toEqual(["0", "0", "0", "0", "0", "2", "5"]);
    expect(
      within(questions).getByRole("link", { name: "Visa insikter" }).getAttribute("href")
    ).toBe("/admin/insights");

    const usage = region("Tokenanvändning senaste 30 dagarna");
    expect(await within(usage).findByText(/^2\s?000$/)).toBeTruthy();
    // The models' shares as one bar, named in its legend.
    expect(within(usage).getByText("Claude").parentElement?.textContent).toMatch(/^Claude: 1,5/);
    expect(within(usage).getByText("GPT")).toBeTruthy();
    expect(within(usage).getByRole("link", { name: "Visa användning" }).getAttribute("href")).toBe(
      "/admin/usage"
    );

    const crawler = region("Crawler");
    expect(await within(crawler).findByText("I kö")).toBeTruthy();
    expect(within(crawler).getByText("Pågående").parentElement?.textContent).toBe("Pågående: 1");
    expect(within(crawler).getByText("Fel och varningar").parentElement?.textContent).toBe(
      "Fel och varningar: 4"
    );
    expect(within(crawler).getByText("Fungerar")).toBeTruthy();
    expect(within(crawler).getByRole("link", { name: "Visa crawler" }).getAttribute("href")).toBe(
      "/admin/crawler"
    );

    const models = region("Modeller som fasas ut");
    expect(
      await within(models).findByText("Inga modeller är utfasade eller på väg att fasas ut")
    ).toBeTruthy();
    expect(within(models).getByRole("link", { name: "Visa modeller" }).getAttribute("href")).toBe(
      "/admin/models"
    );

    // Nothing is left loading.
    await waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeNull());
    await expectNoAxeViolations(container);
  });

  it("leaves out what needs the insights permission for an admin without it", async () => {
    answer(ALL_OK);
    renderOverview();
    const users = region("Aktiva användare");
    expect(await within(users).findByText("42")).toBeTruthy();
    expect(within(users).queryByRole("list")).toBeNull();
    expect(screen.queryByRole("region", { name: /^Frågor till assistenter/ })).toBeNull();
    expect(api.GET).not.toHaveBeenCalledWith(
      expect.stringContaining("/api/v1/analysis/"),
      expect.anything()
    );
  });

  it("counts the models to act on: those about to be retired and deprecated ones still in use", async () => {
    answer({
      ...ALL_OK,
      "/api/v1/ai-models/": ok({
        ...MODELS,
        completion_models: [
          { ...MODELS.completion_models[0], is_deprecated: true },
          { ...MODELS.completion_models[0], id: "m2", deprecation_date: inDays(20) }
        ]
      })
    });
    renderOverview();
    const models = region("Modeller som fasas ut");
    expect(
      (await within(models).findByText("Fasas ut snart")).nextElementSibling?.textContent
    ).toBe("1");
    expect(
      within(models).getByText("Utfasade, fortfarande aktiva").nextElementSibling?.textContent
    ).toBe("1");
  });

  it("fails one card at a time, with a retry that keeps focus and recovers", async () => {
    let attempts = 0;
    answer({
      ...ALL_OK,
      "/api/v1/admin/users/": () => {
        attempts += 1;
        return attempts === 1 ? Promise.reject(new Error("offline")) : Promise.resolve(ok(USERS));
      }
    });
    const { container } = renderOverview();

    const users = region("Aktiva användare");
    expect(await within(users).findByText("Innehållet kunde inte hämtas")).toBeTruthy();
    expect(within(users).queryByRole("status", { busy: true })).toBeNull();
    // The other cards are unaffected.
    expect(await within(region("Crawler")).findByText("I kö")).toBeTruthy();
    await expectNoAxeViolations(container);

    const retry = within(users).getByRole("button", { name: "Försök igen" });
    retry.focus();
    fireEvent.click(retry);
    expect(await within(users).findByText("42")).toBeTruthy();
    expect(within(users).queryByText("Innehållet kunde inte hämtas")).toBeNull();
    expect(attempts).toBe(2);
  });

  it("says so when a tenant has nothing yet, instead of showing zeros", async () => {
    answer({
      ...ALL_OK,
      "/api/v1/token-usage/": ok({
        ...USAGE,
        models: [],
        total_input_token_usage: 0,
        total_output_token_usage: 0,
        total_token_usage: 0
      }),
      "/api/v1/admin/crawler/": ok({
        ...CRAWLER,
        summary: { ongoing: 0, queued: 0, issues: 0 },
        scheduler: { ...CRAWLER.scheduler, status: "unknown", ran_at: null }
      })
    });
    const { container } = renderOverview();

    expect(
      await within(region("Tokenanvändning senaste 30 dagarna")).findByText(
        "Ingen användning de senaste 30 dagarna"
      )
    ).toBeTruthy();
    const crawler = region("Crawler");
    expect(await within(crawler).findByText("Inga indexeringar pågår eller väntar")).toBeTruthy();
    expect(within(crawler).getByText("Status okänd")).toBeTruthy();
    // The links to each page stay, so the admin can still get there.
    expect(screen.getAllByRole("link")).toHaveLength(4);
    await waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeNull());
    await expectNoAxeViolations(container);
  });
});

describe("Behöver åtgärd (decision 30)", () => {
  const attention = () => screen.queryByRole("region", { name: "Behöver åtgärd" });
  const rows = (region: HTMLElement) =>
    within(region)
      .getAllByRole("link")
      .map((link) => [link.textContent, link.getAttribute("href")]);

  it("leads the page when something needs an admin, errors first, each row to its fix", async () => {
    answer({
      ...ALL_OK,
      [PROVIDERS]: ok([
        provider({
          connection_check: {
            status: "failed",
            checked_at: "2026-10-22T13:40:00Z",
            error: "authentication_failed"
          }
        })
      ])
    });
    const { container } = renderOverview();

    const first = await screen.findByRole("region", { name: "Behöver åtgärd" });
    expect(screen.getAllByRole("region")[0]).toBe(first);
    expect(rows(first)).toEqual([
      [
        "Fel: Mistral, Anslutningen misslyckades: API-nyckeln godkändes inte",
        "/admin/models#provider-p1"
      ],
      ["Varning: Crawler, 4 fel och varningar", "/admin/crawler"]
    ]);
    await expectNoAxeViolations(container);
  });

  it.each([
    ["a missing key", { masked_api_key: null }, /^Varning: Mistral, /],
    [
      "a key that expires within 30 days",
      { key_expires_on: inDays(10) },
      /^Varning: Mistral, Nyckeln går ut /
    ],
    [
      "a key that has expired",
      { key_expires_on: inDays(-2) },
      /^Fel: Mistral, Nyckeln har gått ut /
    ]
  ])("raises one row for %s", async (_name, overrides, text) => {
    answer({ ...HEALTHY, [PROVIDERS]: ok([provider(overrides)]) });
    renderOverview();
    const [row, ...rest] = await within(
      await screen.findByRole("region", { name: "Behöver åtgärd" })
    ).findAllByRole("link");
    expect(rest).toEqual([]);
    expect(row!.textContent).toMatch(text);
    expect(row!.getAttribute("href")).toBe("/admin/models#provider-p1");
  });

  it("raises a row for deprecated models still in use", async () => {
    answer({
      ...HEALTHY,
      "/api/v1/ai-models/": ok({
        ...MODELS,
        completion_models: [{ ...MODELS.completion_models[0], is_deprecated: true }]
      })
    });
    renderOverview();
    const region = await screen.findByRole("region", { name: "Behöver åtgärd" });
    const [row] = await within(region).findAllByRole("link");
    expect(row!.textContent).toMatch(/^Varning: /);
    expect(row!.getAttribute("href")).toBe("/admin/models");
  });

  it.each([
    ["degraded", "Varning"],
    ["stale", "Fel"]
  ])("raises a row for a crawler scheduler that is %s", async (status, severity) => {
    answer({
      ...HEALTHY,
      "/api/v1/admin/crawler/": ok({
        ...CRAWLER,
        summary: { ongoing: 0, queued: 0, issues: 0 },
        scheduler: { ...CRAWLER.scheduler, status }
      })
    });
    renderOverview();
    const region = await screen.findByRole("region", { name: "Behöver åtgärd" });
    const [row] = await within(region).findAllByRole("link");
    // As the crawler's card says it: one that has not run is an error.
    expect(row!.textContent).toMatch(new RegExp(`^${severity}: Crawlerns schemaläggare, `));
    expect(row!.getAttribute("href")).toBe("/admin/crawler");
  });

  it("is not there when nothing needs an admin, or a signal cannot be read", async () => {
    answer(HEALTHY);
    renderOverview();
    expect(await within(region("Aktiva användare")).findByText("42")).toBeTruthy();
    await waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeNull());
    expect(attention()).toBeNull();

    cleanup();
    answer({ ...HEALTHY, [PROVIDERS]: () => Promise.reject(new Error("offline")) });
    renderOverview();
    expect(await within(region("Aktiva användare")).findByText("42")).toBeTruthy();
    expect(attention()).toBeNull();
  });
});

describe("AdminOverviewPage on a phone (decision 30)", () => {
  it("lists the areas as rows with how each stands, not as cards", async () => {
    setViewport("phone");
    answer(HEALTHY);
    const { container } = renderOverview();

    const areas = await screen.findByRole("region", { name: "Läget just nu" });
    const links = within(areas).getAllByRole("link");
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "/admin/users",
      "/admin/models",
      "/admin/usage",
      "/admin/crawler"
    ]);
    expect(await within(areas).findByText("42 aktiva · 3 inaktiva konton")).toBeTruthy();
    expect(await within(areas).findByText("1 av 1 aktiva")).toBeTruthy();
    expect(await within(areas).findByText(/^2\s?000 tokens, 30 dagar · 2 modeller$/)).toBeTruthy();
    expect(await within(areas).findByText("1 pågående · 2 i kö")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Aktiva användare" })).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("counts the models the Modeller page lists, and repeats what needs an admin there", async () => {
    setViewport("phone");
    answer({
      ...HEALTHY,
      // A built-in global model has no provider: the Modeller page leaves it out.
      "/api/v1/ai-models/": ok({
        ...MODELS,
        completion_models: [
          ...MODELS.completion_models,
          { ...MODELS.completion_models[0], id: "g1", provider_id: null }
        ],
        rerank_models: [
          { id: "r1", provider_id: "p1", is_org_enabled: true },
          { id: "r2", provider_id: "p1", is_org_enabled: false },
          { id: "r3", provider_id: null, is_org_enabled: true }
        ]
      }),
      [PROVIDERS]: ok([provider({ masked_api_key: null })])
    });
    renderOverview();
    const areas = await screen.findByRole("region", { name: "Läget just nu" });
    expect(
      await within(areas).findByRole("link", {
        name: /^Modeller ?, Behöver åtgärd ?· 2 av 3 aktiva$/
      })
    ).toBeTruthy();
  });

  it("adds the week's questions for an admin with the insights permission", async () => {
    setViewport("phone");
    answer(HEALTHY);
    renderOverview({ insights: true });
    const areas = await screen.findByRole("region", { name: "Läget just nu" });
    expect(
      await within(areas).findByRole("link", { name: /^Frågor ?, 7 frågor senaste 7 dagarna$/ })
    ).toBeTruthy();
  });
});

it("shows the active user card on a portrait tablet", async () => {
  setViewport("tablet-portrait");
  answer(ALL_OK);
  renderOverview();
  const card = await screen.findByRole("region", { name: "Aktiva användare" });
  expect(await within(card).findByText("42")).toBeTruthy();
  expect(screen.queryByRole("region", { name: "Läget just nu" })).toBeNull();
});
