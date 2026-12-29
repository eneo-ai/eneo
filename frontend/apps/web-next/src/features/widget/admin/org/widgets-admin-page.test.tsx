// @vitest-environment jsdom
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp, testQueryClient } from "@/test/render";
import { accessReview, overview, overviewItem, policy, template } from "./fixtures";

const api = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn(), PATCH: vi.fn(), DELETE: vi.fn() }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));

import { router } from "@/test/navigation";
import { WidgetsAdminPage } from "./widgets-admin-page";

function ok(data: unknown) {
  return Promise.resolve({ data, response: new Response("{}") });
}

function reviewWithServers(...names: string[]) {
  return accessReview(
    names.map((name) => ({
      kind: "tool",
      name: "Lookup",
      server_name: name,
      state: "allowed",
      grant: { assistant_id: "a1", kind: "tool", server_id: name, resource_id: "t1" }
    }))
  );
}

function showPage({
  items = [overviewItem()],
  templates = [template()],
  saved = policy,
  route = "/admin/widgets",
  queryClient = testQueryClient()
}: {
  items?: ReturnType<typeof overviewItem>[];
  templates?: ReturnType<typeof template>[];
  saved?: typeof policy;
  route?: string;
  queryClient?: ReturnType<typeof testQueryClient>;
} = {}) {
  api.GET.mockImplementation((path: string) => {
    switch (path) {
      case "/api/v1/admin/widgets/":
        return ok(overview(items));
      case "/api/v1/admin/widget-policy/":
        return ok(saved);
      case "/api/v1/widget-templates/":
        return ok({ items: templates, count: templates.length, total_count: templates.length });
      default:
        return Promise.resolve({
          error: { message: "Not found" },
          response: new Response("{}", { status: 404 })
        });
    }
  });
  return renderInApp(<WidgetsAdminPage />, { route, queryClient });
}

afterEach(() => {
  api.GET.mockReset();
  api.POST.mockReset();
  api.PATCH.mockReset();
  api.DELETE.mockReset();
});

describe("WidgetsAdminPage", () => {
  it("keeps archived usage without editor links, visitor access or live tools", async () => {
    showPage({
      items: [
        overviewItem({
          id: "old",
          name: "Historik",
          status: "archived",
          questions_7d: 37,
          access_review: reviewWithServers("New server")
        }),
        overviewItem()
      ]
    });
    await screen.findByRole("heading", { name: /Historik/ });
    expect(document.querySelectorAll('a[href*="widget=old"]')).toHaveLength(0);
    const history = screen.getByRole("heading", { name: /Historik/ }).closest("article");
    expect(history?.textContent).toContain("37");
    expect(history?.textContent).not.toContain("New server");
    expect(history?.textContent).not.toContain("Åtkomst och regler för besökare");
    expect(document.querySelectorAll('a[href*="widget=w1"]')).toHaveLength(2);
  });
  it("compares changed access from the overview without space membership", async () => {
    const paused = overviewItem({
      status: "paused",
      revision: 2,
      access_review: accessReview([], true)
    });
    showPage({ items: [paused] });
    const resume = await screen.findByRole("button", { name: "Återuppta" });
    expect(resume.getAttribute("aria-describedby")).toBe(
      screen.getByText(/Kontrollera vilka källor/).id
    );
    fireEvent.click(resume);
    const confirm = await screen.findByRole("button", { name: "Godkänn och aktivera" });
    const updated = overviewItem({
      ...paused,
      revision: 3,
      access_review: {
        ...accessReview(),
        show_sources: false,
        show_specialist_answers: true,
        approval_required: true,
        changes_since_approval: [{ kind: "collection", added: 2, removed: 1 }],
        daily_token_budget: 750000,
        messages_per_visitor_10min: 3,
        messages_per_ip_hour: 17,
        max_question_chars: 725,
        max_session_turns: 12,
        allowed_origins: ["https://new.example.org"]
      }
    });
    api.POST.mockResolvedValue({
      error: { detail: { code: "widget_revision_conflict" } },
      response: new Response("{}", { status: 409 })
    });
    api.GET.mockImplementation((path: string) =>
      path === "/api/v1/admin/widgets/"
        ? ok(overview([overviewItem({ id: "unrelated" }), updated]))
        : Promise.reject(new Error("No space access"))
    );
    fireEvent.click(confirm);
    const dialog = within(screen.getByRole("dialog"));
    const review = within(dialog.getByRole("region", { name: "Åtkomst och regler för besökare" }));
    await review.findByText("https://new.example.org");
    expect(document.activeElement).toBe(
      review.getByText(/Widgeten eller dess åtkomst har ändrats/)
    );
    const previous = review.getByText("Visa tidigare uppgifter");
    expect(previous.closest("details")?.open).toBe(false);
    expect(review.getByText("Version 3")).toBeTruthy();
    fireEvent.click(previous);
    expect(previous.closest("details")?.open).toBe(true);
    expect(review.getByText("Version 2")).toBeTruthy();
    expect(review.getByText("https://www.kommun.se")).toBeTruthy();
    const values = (label: string) =>
      review
        .getAllByText(label, { selector: "dt" })
        .map((term) => term.nextElementSibling?.textContent);
    expect(values("Visa källor")).toEqual(["Nej", "Ja"]);
    expect(values("Visa specialistsvar")).toEqual(["Ja", "Nej"]);
    expect(review.getByText("Samling · 2 tillkommer, 1 försvinner")).toBeTruthy();
    expect(
      review.getByText(/Dygnsbudgeten har ändrats från 500\s000 till 750\s000 token/)
    ).toBeTruthy();
    expect(values("Meddelanden per besökare på 10 minuter")).toEqual(["3", "10"]);
    expect(values("Meddelanden per IP-adress och timme")).toEqual(["17", "60"]);
    expect(values("Maximalt antal tecken per fråga")).toEqual(["725", "800"]);
    expect(values("Maximalt antal frågor per konversation")).toEqual(["12", "30"]);
    await act(async () => {
      await expectNoAxeViolations(document.body);
    });
    expect(api.POST).toHaveBeenCalledOnce();
  });

  it("submits the reviewed revision only once while activation is pending", async () => {
    showPage({ items: [overviewItem({ status: "paused", revision: 12 })] });
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => (finish = resolve));
    api.POST.mockImplementation(async () => {
      await pending;
      return ok(overviewItem({ revision: 13 }));
    });
    fireEvent.click(await screen.findByRole("button", { name: "Återuppta" }));
    const confirm = await screen.findByRole("button", { name: "Godkänn och aktivera" });
    expect(api.POST).not.toHaveBeenCalled();
    confirm.focus();
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    expect(api.POST).toHaveBeenCalledOnce();
    expect(confirm.getAttribute("aria-busy")).toBe("true");
    expect(document.activeElement).toBe(confirm);
    expect(api.POST).toHaveBeenCalledWith(
      "/api/v1/widgets/{id}/activate/",
      expect.objectContaining({
        params: { path: { id: "w1" } },
        body: { revision: 12, access_fingerprint: "abc" }
      })
    );
    await act(async () => finish());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
  it("explains early budget stops in the overview", async () => {
    showPage({ items: [overviewItem({ budget_used_today: 400, budget_allows_question: false })] });
    expect(await screen.findByText(/Dagsbudgeten räcker inte/)).toBeTruthy();
  });

  it("shows the totals and one card per widget, and the tabs carry their counts", async () => {
    const { container } = showPage({
      items: [overviewItem(), overviewItem({ id: "w2", name: "HR-chatt", status: "draft" })]
    });
    await screen.findByRole("heading", { level: 1, name: "Webbwidgetar" });
    // One active widget is counted in the singular.
    expect(await screen.findByText("1 aktiv")).toBeTruthy();
    const list = screen.getByRole("list", {
      name: "Widgetar med placering, status och användning"
    });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(within(list).getAllByRole("heading", { level: 2 })).toHaveLength(2);
    expect(within(list).getByRole("link", { name: "Kontaktchatt" }).getAttribute("href")).toBe(
      "/spaces/s1/assistants/a1/widget?widget=w1"
    );
    expect(within(list).getAllByText("Kundtjänst · Kontakt · 1 tillåten webbplats")).toHaveLength(
      2
    );
    const tabs = screen.getByRole("tablist", { name: "Webbwidgetar" });
    expect(within(tabs).getByRole("tab", { name: /Widgetar/ }).textContent).toContain("2");
    expect(within(tabs).getByRole("tab", { name: /Widgetmallar/ }).textContent).toContain("1");
    await act(async () => {
      await expectNoAxeViolations(container);
    });
  });

  it("flags an active widget that is not serving as configured", async () => {
    showPage({ items: [overviewItem({ activation_blockers: ["subtitle_empty"] })] });
    expect(await screen.findByText(/Aktiv, men behöver åtgärdas: /)).toBeTruthy();
  });

  it("asks before pausing a live widget, then pauses it and reloads the list", async () => {
    // The editor's cache of the space's widgets, fresh from a recent visit.
    const queryClient = testQueryClient();
    const editorKey = ["spaces", "s1", "widgets"];
    queryClient.setQueryData(editorKey, [{ id: "w1", status: "active", revision: 3 }]);
    showPage({ queryClient });
    api.POST.mockImplementation(() => ok(overviewItem({ status: "paused" })));
    fireEvent.click(await screen.findByRole("button", { name: "Pausa" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Pausa Kontaktchatt?" });
    expect(api.POST).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Pausa" }));
    await waitFor(() =>
      expect(api.POST).toHaveBeenCalledWith("/api/v1/widgets/{id}/pause/", {
        params: { path: { id: "w1" } }
      })
    );
    await waitFor(() =>
      expect(
        api.GET.mock.calls.filter(([p]) => p === "/api/v1/admin/widgets/").length
      ).toBeGreaterThan(1)
    );
    // Reopening the editor within its stale time must not reuse the old revision.
    expect(queryClient.getQueryState(editorKey)?.isInvalidated).toBe(true);
  });

  it("locks an editor pause without activating the widget, even if resume is blocked", async () => {
    const paused = overviewItem({
      status: "paused",
      activation_blockers: ["target_not_published"]
    });
    const locked = { ...paused, status: "paused_by_admin" as const };
    showPage({ items: [paused] });
    const lock = await screen.findByRole("button", { name: "Lås pausen" });
    const resume = screen.getByRole("button", { name: "Återuppta" });
    expect(resume.getAttribute("aria-disabled") ?? String(resume.hasAttribute("disabled"))).toBe(
      "true"
    );
    lock.focus();
    fireEvent.click(lock);
    const dialog = await screen.findByRole("alertdialog", { name: "Lås pausen för Kontaktchatt?" });
    expect(dialog.textContent).toContain("Bara en administratör kan återuppta den");
    expect(api.POST).not.toHaveBeenCalled();
    api.POST.mockImplementation(() => ok(locked));
    api.GET.mockImplementation(() => ok(overview([locked])));
    fireEvent.click(within(dialog).getByRole("button", { name: "Lås pausen" }));
    await screen.findByText("Pausad av administratör");
    expect(api.POST).toHaveBeenCalledExactlyOnceWith("/api/v1/widgets/{id}/pause/", {
      params: { path: { id: paused.id } }
    });
    expect(screen.queryByRole("button", { name: "Lås pausen" })).toBeNull();
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { name: /Kontaktchatt/ }))
    );
  });

  it("returns focus to the active filter when pausing removes the card", async () => {
    showPage();
    const filter = await screen.findByRole("switch", { name: "Visa bara aktiva" });
    fireEvent.click(filter);
    const paused = overviewItem({ status: "paused" });
    api.POST.mockImplementation(() => ok(paused));
    api.GET.mockImplementation(() => ok(overview([paused])));
    const pause = screen.getByRole("button", { name: "Pausa" });
    pause.focus();
    fireEvent.click(pause);
    const dialog = await screen.findByRole("alertdialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Pausa" }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: /Kontaktchatt/ })).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(filter));
  });

  it("only offers activation when nothing blocks it", async () => {
    showPage({
      items: [
        overviewItem({ id: "w1", name: "Klar", status: "draft" }),
        overviewItem({
          id: "w2",
          name: "Blockerad",
          status: "draft",
          activation_blockers: ["no_origins"]
        })
      ]
    });
    const ready = await screen.findByRole("group", { name: "Åtgärder för Klar" });
    const activate = within(ready).getByRole("button", { name: "Aktivera" });
    expect(activate.hasAttribute("disabled")).toBe(false);
    const notice = screen.getByText(/Godkända specialister/);
    expect(activate.getAttribute("aria-describedby")?.split(" ")).toContain(notice.id);
    const blocked = screen.getByRole("group", { name: "Åtgärder för Blockerad" });
    const button = within(blocked).getByRole("button", { name: "Aktivera" });
    expect(button.getAttribute("aria-disabled") ?? String(button.hasAttribute("disabled"))).toBe(
      "true"
    );
    expect(within(blocked).getByText(/Kan inte aktiveras: /)).toBeTruthy();
  });

  it("names the MCP servers outside Eneo a widget reaches", async () => {
    showPage({
      items: [overviewItem({ access_review: reviewWithServers("Ärendesystemet", "Bokningen") })]
    });
    expect(
      await screen.findByText("MCP-servrar utanför Eneo: Ärendesystemet, Bokningen")
    ).toBeTruthy();
  });
});

describe("WidgetsAdminPage policy", () => {
  it.each([
    ["Tillåt webbsökning i widgetar", "allow_web_search", false],
    ["Kräv administratörsgodkännande för publicering", "require_admin_approval", true]
  ] as const)("saves %s independently", async (name, key, value) => {
    api.PATCH.mockImplementation((_path: string, init: { body: Record<string, unknown> }) =>
      ok({ ...policy, ...init.body })
    );
    showPage({ route: "/admin/widgets?tab=policy" });
    fireEvent.click(await screen.findByRole("switch", { name: new RegExp(name) }));
    await waitFor(
      () =>
        expect(api.PATCH).toHaveBeenCalledWith(
          "/api/v1/admin/widget-policy/",
          expect.objectContaining({ body: { [key]: value } })
        ),
      { timeout: 3000 }
    );
  });

  const accessApproval = { name: /^Kräv godkännande av nya resurser/ };
  const savesAccessApproval = (required: boolean) =>
    waitFor(
      () =>
        expect(api.PATCH).toHaveBeenCalledWith(
          "/api/v1/admin/widget-policy/",
          expect.objectContaining({ body: { require_access_approval: required } })
        ),
      { timeout: 3000 }
    );

  it("resource approval asks before it takes resources from live widgets", async () => {
    api.PATCH.mockImplementation((_path: string, init: { body: Record<string, unknown> }) =>
      ok({ ...policy, ...init.body })
    );
    showPage({
      items: [overviewItem(), overviewItem({ id: "w2", name: "HR-chatt" })],
      route: "/admin/widgets?tab=policy"
    });
    await screen.findByText("2 aktiva");
    const toggle = await screen.findByRole<HTMLInputElement>("switch", accessApproval);

    fireEvent.click(toggle);
    const dialog = await screen.findByRole("alertdialog", {
      name: "Kräv godkännande av resurser?"
    });
    expect(dialog.textContent).toContain(
      "källor, bilagor, verktyg och specialister som inte är godkända"
    );
    const list = within(dialog).getByRole("list");
    expect(list.textContent).toContain("Tidigare godkännanden gäller fortfarande");
    expect(list.textContent).toContain("Pausa, granska och återaktivera");
    expect(within(dialog).getByRole("term").textContent).toBe("Aktiva widgetar totalt");
    expect(within(dialog).getByRole("definition").textContent).toBe("2");
    await act(async () => {
      await expectNoAxeViolations(document.body);
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Avbryt" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(toggle.checked).toBe(false);
    expect(api.PATCH).not.toHaveBeenCalled();

    fireEvent.click(toggle);
    fireEvent.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Slå på kravet" })
    );
    await savesAccessApproval(true);
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    await waitFor(() => expect(toggle.checked).toBe(true));
  });

  it.each([0, 1])(
    "asks with a fresh count of %i even if the cached count was zero",
    async (active) => {
      showPage({ items: [], route: "/admin/widgets?tab=policy" });
      await screen.findByText("0 aktiva");
      api.GET.mockImplementationOnce(() => ok(overview(active ? [overviewItem()] : [])));
      fireEvent.click(await screen.findByRole("switch", accessApproval));
      const dialog = await screen.findByRole("alertdialog");
      expect(within(dialog).getByRole("definition").textContent).toBe(String(active));
      expect(api.PATCH).not.toHaveBeenCalled();
    }
  );

  it.each(["success", "failure"])(
    "discards a late overview %s when leaving Policy during confirmation",
    async (result) => {
      const { queryClient } = showPage({ route: "/admin/widgets?tab=policy" });
      await screen.findByText("1 aktiv");
      let finish!: () => void;
      const pending = new Promise<void>((resolve) => (finish = resolve));
      api.GET.mockImplementationOnce(async () => {
        await pending;
        if (result === "failure") throw new Error("Unavailable");
        return ok(overview([]));
      });
      fireEvent.click(await screen.findByRole("switch", accessApproval));
      expect(queryClient.isFetching()).toBe(1);
      fireEvent.click(screen.getByRole("tab", { name: /Widgetar/ }));
      await screen.findByRole("switch", { name: "Visa bara aktiva" });
      finish();
      await waitFor(() => expect(queryClient.isFetching()).toBe(0));
      expect(screen.queryByRole("alertdialog")).toBeNull();
      fireEvent.click(screen.getByRole("tab", { name: /Policy/ }));
      const toggle = await screen.findByRole("switch", accessApproval);
      expect(screen.queryByRole("alertdialog")).toBeNull();
      expect(api.PATCH).not.toHaveBeenCalled();
      fireEvent.click(toggle);
      const dialog = await screen.findByRole("alertdialog");
      expect(within(dialog).getByRole("definition").textContent).toBe("1");
    }
  );

  it("turning resource approval off gives access back, so it never asks", async () => {
    api.PATCH.mockImplementation((_path: string, init: { body: Record<string, unknown> }) =>
      ok({ ...policy, ...init.body })
    );
    showPage({
      saved: { ...policy, require_access_approval: true },
      route: "/admin/widgets?tab=policy"
    });
    await screen.findByText("1 aktiv");
    fireEvent.click(await screen.findByRole("switch", accessApproval));
    await savesAccessApproval(false);
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("resource approval asks while the number of live widgets is unknown", async () => {
    api.GET.mockImplementation((path: string) =>
      path === "/api/v1/admin/widget-policy/"
        ? ok(policy)
        : Promise.resolve({
            error: { message: "Unavailable" },
            response: new Response("{}", { status: 503 })
          })
    );
    renderInApp(<WidgetsAdminPage />, { route: "/admin/widgets?tab=policy" });
    fireEvent.click(await screen.findByRole("switch", accessApproval));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Kräv godkännande av resurser?"
    });
    expect(dialog.textContent).toContain("Det gick inte att hämta antalet aktiva widgetar");
    expect(api.PATCH).not.toHaveBeenCalled();
  });

  it("an organisation can refuse widgets whose assistant uses tools outside Eneo", async () => {
    api.PATCH.mockImplementation((_path: string, init: { body: Record<string, unknown> }) =>
      ok({ ...policy, ...init.body })
    );
    showPage({ route: "/admin/widgets?tab=policy" });
    const allow = await screen.findByRole("switch", {
      name: /^Tillåt assistentens externa MCP-verktyg/
    });
    expect((allow as HTMLInputElement).checked).toBe(true);
    fireEvent.click(allow);
    await waitFor(
      () =>
        expect(api.PATCH).toHaveBeenCalledWith(
          "/api/v1/admin/widget-policy/",
          expect.objectContaining({ body: { allow_external_tools: false } })
        ),
      { timeout: 2000 }
    );
  });

  it("a policy change refreshes the overview, whose blockers fold the policy in", async () => {
    api.PATCH.mockImplementation((_path: string, init: { body: Record<string, unknown> }) =>
      ok({ ...policy, ...init.body })
    );
    const { queryClient } = showPage({ route: "/admin/widgets?tab=policy" });
    // A space's widget list, cached by an editor visited before the change.
    queryClient.setQueryData(["spaces", "s1", "widgets"], { items: [], count: 0, total_count: 0 });
    queryClient.setQueryData(["spaces", "s1"], { id: "s1" });
    fireEvent.click(await screen.findByRole("switch", { name: "Tillåt widgetar utan botskydd" }));
    await waitFor(
      () =>
        expect(api.PATCH).toHaveBeenCalledWith(
          "/api/v1/admin/widget-policy/",
          expect.objectContaining({ body: { allow_bot_protection_none: true } })
        ),
      { timeout: 2000 }
    );
    await waitFor(() => {
      const refetched =
        api.GET.mock.calls.filter(([p]) => p === "/api/v1/admin/widgets/").length > 1;
      const stale = queryClient.getQueryState(["admin", "widgets", "overview"])?.isInvalidated;
      expect(refetched || stale === true).toBe(true);
    });
    // Editors fold the policy into their widgets' blockers too; the space itself is untouched.
    await waitFor(() =>
      expect(queryClient.getQueryState(["spaces", "s1", "widgets"])?.isInvalidated).toBe(true)
    );
    expect(queryClient.getQueryState(["spaces", "s1"])?.isInvalidated).toBe(false);
  });

  it("the maximum budget may reach the API's ceiling but not pass it", async () => {
    api.PATCH.mockImplementation((_path: string, init: { body: Record<string, unknown> }) =>
      ok({ ...policy, ...init.body })
    );
    const { queryClient } = showPage({ route: "/admin/widgets?tab=policy" });
    const budget = (await screen.findByRole("spinbutton", {
      name: /Högsta dagliga tokenbudget/
    })) as HTMLInputElement;
    // Numbers are committed when the field is left, never per keystroke.
    fireEvent.change(budget, { target: { value: "2000000000" } });
    fireEvent.blur(budget);
    await waitFor(
      () =>
        expect(api.PATCH).toHaveBeenCalledWith(
          "/api/v1/admin/widget-policy/",
          expect.objectContaining({ body: { max_daily_token_budget: 2_000_000_000 } })
        ),
      { timeout: 2000 }
    );
    expect(queryClient.getQueryData(["widget-policy"])).toMatchObject({
      max_daily_token_budget: 2_000_000_000
    });
    // Beyond the ceiling, or below the floor, it stays in the field, unsaved.
    for (const outside of ["2000000001", "500"]) {
      fireEvent.change(budget, { target: { value: outside } });
      fireEvent.blur(budget);
      expect(budget.value).toBe(outside);
      expect(budget.getAttribute("aria-invalid")).toBe("true");
    }
    await new Promise((resolve) => setTimeout(resolve, 800));
    expect(api.PATCH).toHaveBeenCalledTimes(1);
  });

  it("holds a minimum above the maximum until the pair is valid, then saves both", async () => {
    api.PATCH.mockImplementation((_path: string, init: { body: Record<string, unknown> }) =>
      ok({ ...policy, ...init.body })
    );
    showPage({ route: "/admin/widgets?tab=policy" });
    const min = await screen.findByRole("spinbutton", { name: /Minst dagar/ });
    const max = screen.getByRole("spinbutton", { name: /Högst dagar/ });
    fireEvent.change(min, { target: { value: "400" } });
    fireEvent.blur(min);
    expect(await screen.findByText(/Minsta lagringstid får inte vara längre/)).toBeTruthy();
    expect(api.PATCH).not.toHaveBeenCalled();
    fireEvent.change(max, { target: { value: "500" } });
    fireEvent.blur(max);
    await waitFor(
      () =>
        expect(api.PATCH).toHaveBeenCalledWith(
          "/api/v1/admin/widget-policy/",
          expect.objectContaining({ body: { min_retention_days: 400, max_retention_days: 500 } })
        ),
      { timeout: 2000 }
    );
    // The field is clean again; the announcer keeps the message it read out.
    expect(min.getAttribute("aria-invalid")).not.toBe("true");
    expect(
      within(screen.getByRole("tabpanel")).queryByText(/Minsta lagringstid får inte vara längre/)
    ).toBeNull();
  });

  describe("a retention bound that its field rejects", () => {
    async function showRetention() {
      let saved = policy;
      api.PATCH.mockImplementation((_path: string, init: { body: Partial<typeof policy> }) => {
        saved = { ...saved, ...init.body };
        return ok(saved);
      });
      showPage({ route: "/admin/widgets?tab=policy" });
      const min = await screen.findByRole<HTMLInputElement>("spinbutton", { name: /Minst dagar/ });
      const max = screen.getByRole<HTMLInputElement>("spinbutton", { name: /Högst dagar/ });
      const enter = (field: HTMLInputElement, value: string) => {
        fireEvent.change(field, { target: { value } });
        fireEvent.blur(field);
      };
      const sent = () => api.PATCH.mock.calls.map(([, init]) => init.body);
      const asksBeforeLeaving = () =>
        !window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
      return { min, max, enter, sent, asksBeforeLeaving };
    }

    it("is not sent with the other bound, nor is the number it replaced", async () => {
      const { min, max, enter, sent, asksBeforeLeaving } = await showRetention();
      enter(min, "400");
      enter(min, "4000");
      enter(max, "500");
      await waitFor(() => expect(sent()).toEqual([{ max_retention_days: 500 }]), { timeout: 2000 });
      expect(min.value).toBe("4000");
      expect(min.getAttribute("aria-invalid")).toBe("true");
      expect(asksBeforeLeaving()).toBe(true);

      enter(min, "400");
      await waitFor(
        () => expect(sent()).toEqual([{ max_retention_days: 500 }, { min_retention_days: 400 }]),
        { timeout: 2000 }
      );
      await waitFor(() => expect(asksBeforeLeaving()).toBe(false));
    });

    it("no longer holds back a bound that is valid without it", async () => {
      const { min, max, enter, sent } = await showRetention();
      enter(min, "400");
      enter(max, "390");
      expect(max.getAttribute("aria-invalid")).toBe("true");
      enter(min, "abc");
      expect(max.getAttribute("aria-invalid")).not.toBe("true");
      await waitFor(() => expect(sent()).toEqual([{ max_retention_days: 390 }]), { timeout: 2000 });
      expect(min.value).toBe("abc");
    });
  });
});

describe("WidgetsAdminPage templates", () => {
  it("creates a template and opens its editor", async () => {
    api.POST.mockImplementation(() => ok(template({ id: "t9", name: "Ny mall" })));
    showPage({ route: "/admin/widgets?tab=templates" });
    fireEvent.click(await screen.findByRole("button", { name: "Ny mall" }));
    await waitFor(() =>
      expect(api.POST).toHaveBeenCalledWith("/api/v1/admin/widget-templates/", {
        body: { name: "Ny mall" }
      })
    );
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/admin/widgets/templates/t9"));
    // Leaving can be declined (an unsaved edit elsewhere); the button must work again.
    fireEvent.click(screen.getByRole("button", { name: "Ny mall" }));
    await waitFor(() => expect(api.POST).toHaveBeenCalledTimes(2));
  });

  it("sets the default and asks before deleting", async () => {
    api.PATCH.mockImplementation(() => ok(template({ is_default: true })));
    api.DELETE.mockImplementation(() => ok(null));
    const { queryClient } = showPage({ route: "/admin/widgets?tab=templates" });
    const previous = template({ id: "previous", is_default: true });
    queryClient.setQueryData(["widget-templates", previous.id], previous);
    const list = await screen.findByRole("list", { name: "Widgetmallar" });
    expect(within(list).getByRole("link", { name: "Kommunmallen" }).getAttribute("href")).toBe(
      "/admin/widgets/templates/t1"
    );
    fireEvent.click(within(list).getByRole("button", { name: "Ange som standard" }));
    await waitFor(() =>
      expect(api.PATCH).toHaveBeenCalledWith("/api/v1/admin/widget-templates/{id}/", {
        params: { path: { id: "t1" } },
        body: { is_default: true }
      })
    );
    expect(await within(list).findByText("Standard")).toBeTruthy();
    expect(queryClient.getQueryData(["widget-templates", previous.id])).toMatchObject({
      is_default: false
    });

    fireEvent.click(within(list).getByRole("button", { name: "Ta bort" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Ta bort mallen?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Ta bort" }));
    await waitFor(() =>
      expect(api.DELETE).toHaveBeenCalledWith("/api/v1/admin/widget-templates/{id}/", {
        params: { path: { id: "t1" } }
      })
    );
    await waitFor(() => expect(screen.queryByRole("link", { name: "Kommunmallen" })).toBeNull());
    expect(queryClient.getQueryData(["widget-templates", "t1"])).toBeUndefined();
  });
});
