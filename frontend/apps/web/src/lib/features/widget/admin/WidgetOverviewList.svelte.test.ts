import { invalidateAll } from "$app/navigation";
import { accessReview } from "./widgetReviewFixture";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { EneoError, type WidgetOverview, type WidgetOverviewItem } from "@eneo/eneo-js";
import { describe, expect, test, vi } from "vitest";
import "../../../../app.css";

vi.mock("$app/navigation", () => ({ invalidateAll: vi.fn() }));
vi.mock("$lib/paraglide/messages", () => ({
  m: new Proxy<Record<string, (params?: Record<string, string>) => string>>(
    {},
    {
      get: (_target, key) => (params?: Record<string, string>) =>
        params ? `${String(key)}(${Object.values(params).join("|")})` : String(key)
    }
  )
}));
vi.mock("$lib/paraglide/runtime", () => ({
  getLocale: () => "sv",
  localizeHref: (href: string) => href
}));

import WidgetOverviewList from "./WidgetOverviewList.svelte";

function item(overrides: Partial<WidgetOverviewItem>): WidgetOverviewItem {
  return {
    id: "w1",
    revision: 1,
    name: "Kontaktchatt",
    status: "active",
    space_id: "s1",
    space_name: "Kundtjänst",
    target_id: "a1",
    assistant_name: "Kontakt",
    allowed_origins: ["https://www.kommun.se"],
    activation_blockers: [],
    access_review: accessReview(),
    daily_token_budget: 1000,
    budget_used_today: 0,
    budget_allows_question: true,
    questions_7d: 0,
    questions_30d: 0,
    input_tokens_30d: 0,
    output_tokens_30d: 0,
    blocked_30d: 0,
    helpful_30d: 0,
    unhelpful_30d: 0,
    last_activity: null,
    ...overrides
  } as WidgetOverviewItem;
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

function renderList(
  items: WidgetOverviewItem[],
  { activate = vi.fn(), latest = vi.fn(), pause = vi.fn() } = {}
) {
  const overview = {
    totals: { widgets: items.length, active: 0, questions_30d: 0, tokens_30d: 0, blocked_30d: 0 },
    items
  } as unknown as WidgetOverview;
  const screen = render(WidgetOverviewList, {
    overview,
    eneo: { widgets: { activate, overview: latest, pause } } as never
  });
  return (updated: WidgetOverviewItem[]) =>
    screen.rerender({ overview: { ...overview, items: updated } });
}

describe("WidgetOverviewList", () => {
  test("keeps archived usage without editor links, visitor access or live tools", async () => {
    renderList([
      item({
        id: "old",
        name: "Historik",
        status: "archived",
        questions_7d: 37,
        access_review: reviewWithServers("New server")
      }),
      item({})
    ]);
    await expect.element(page.getByRole("heading", { name: /Historik/ })).toBeVisible();
    expect(document.querySelectorAll('a[href*="widget=old"]')).toHaveLength(0);
    const history = page
      .getByRole("heading", { name: /Historik/ })
      .element()
      .closest("li");
    expect(history?.textContent).toContain("37");
    expect(history?.textContent).not.toContain("New server");
    expect(history?.textContent).not.toContain("widget_admin_review_access");
    expect(history?.textContent).not.toContain("widget_admin_review_unavailable");
    expect(document.querySelectorAll('a[href*="widget=w1"]')).toHaveLength(2);
  });
  test("compares changed access from the overview without requiring space membership", async () => {
    const paused = item({ status: "paused", revision: 2, access_review: accessReview([], true) });
    const updated = item({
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
    const activate = vi.fn().mockRejectedValue(
      new EneoError("changed", "RESPONSE", 409, 0, {
        detail: { code: "widget_revision_conflict" }
      })
    );
    const latest = vi.fn().mockResolvedValue({ items: [item({ id: "unrelated" }), updated] });
    renderList([paused], { activate, latest });
    await expect
      .element(page.getByRole("button", { name: "widget_admin_resume" }))
      .toHaveAccessibleDescription("widget_admin_external_tools_note");
    await userEvent.click(page.getByRole("button", { name: "widget_admin_resume" }));
    await userEvent.click(page.getByRole("button", { name: "widget_admin_review_confirm" }));
    const dialog = page.getByRole("alertdialog");
    await expect.element(dialog.getByText("widget_admin_review_revision(3)")).toBeVisible();
    await expect.element(dialog.getByText("widget_admin_review_changed")).toHaveFocus();
    await expect.element(dialog.getByText("https://new.example.org")).toBeVisible();
    const values = (label: string) =>
      dialog
        .getByText(label, { exact: true })
        .elements()
        .filter((term) => term.checkVisibility())
        .map((term) => term.nextElementSibling?.textContent?.trim());
    expect(values("widget_admin_show_sources")).toEqual(["no"]);
    expect(values("widget_admin_show_specialist_answers")).toEqual(["yes"]);
    await userEvent.tab();
    await expect.element(dialog.getByText("widget_admin_review_previous")).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    await expect.element(dialog.getByText("widget_admin_review_revision(2)")).toBeVisible();
    await expect.element(dialog.getByText("https://www.kommun.se")).toBeVisible();
    expect(values("widget_admin_show_sources")).toEqual(["no", "yes"]);
    expect(values("widget_admin_show_specialist_answers")).toEqual(["yes", "no"]);
    await expect
      .element(
        dialog.getByText("widget_admin_review_grant_change(widget_admin_kind_collection|2|1)")
      )
      .toBeVisible();
    await expect
      .element(dialog.getByText(/widget_admin_review_budget_change\(500\s?000\|750\s?000\)/))
      .toBeVisible();
    expect(values("widget_admin_messages_per_visitor")).toEqual(["3", "10"]);
    expect(values("widget_admin_messages_per_ip")).toEqual(["17", "60"]);
    expect(values("widget_admin_review_question_length")).toEqual(["725", "800"]);
    expect(values("widget_admin_max_turns")).toEqual(["12", "30"]);
    expect(activate).toHaveBeenCalledOnce();
  });

  test("returns focus to the opener when the browser did not focus it on click", async () => {
    renderList([item({ status: "paused" })]);
    const resume = page.getByRole("button", { name: "widget_admin_resume" });
    // Safari can dispatch a click without moving focus to the button.
    resume.element().dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await expect.element(page.getByRole("alertdialog")).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    await expect.element(resume).toHaveFocus();
  });

  test("focus follows the widget when its status replaces the action button", async () => {
    const refresh = renderList([item({ status: "paused" })]);
    vi.mocked(invalidateAll).mockImplementationOnce(async () => {
      await refresh([item({ status: "active" })]);
    });
    await userEvent.click(page.getByRole("button", { name: "widget_admin_resume" }));
    await userEvent.click(page.getByRole("button", { name: "widget_admin_review_confirm" }));
    await expect
      .element(page.getByRole("heading", { name: /Kontaktchatt.*widget_admin_status_active/ }))
      .toHaveFocus();
  });

  test("an admin can lock an editor pause even when activation is blocked", async () => {
    const paused = item({ status: "paused", activation_blockers: ["target_not_published"] });
    const activate = vi.fn();
    const pause = vi.fn();
    const refresh = renderList([paused], { activate, pause });
    vi.mocked(invalidateAll).mockImplementationOnce(async () => {
      await refresh([{ ...paused, status: "paused_by_admin" }]);
    });
    const lock = page.getByRole("button", { name: "widget_admin_lock_pause" });
    await expect.element(page.getByRole("button", { name: "widget_admin_resume" })).toBeDisabled();
    await userEvent.click(lock);
    const dialog = page.getByRole("alertdialog");
    await expect.element(dialog).toHaveTextContent("widget_admin_overview_lock_pause_description");
    expect(pause).not.toHaveBeenCalled();
    await userEvent.click(dialog.getByRole("button", { name: "widget_admin_lock_pause" }));
    await expect.element(lock).not.toBeInTheDocument();
    expect(pause).toHaveBeenCalledExactlyOnceWith({ id: paused.id });
    expect(activate).not.toHaveBeenCalled();
    await expect
      .element(
        page.getByRole("heading", { name: /Kontaktchatt.*widget_admin_status_paused_by_admin/ })
      )
      .toHaveFocus();
  });

  test("a paused widget leaves focus on the active filter when its card disappears", async () => {
    const refresh = renderList([item({ status: "active" })]);
    vi.mocked(invalidateAll).mockImplementationOnce(async () => {
      await refresh([item({ status: "paused" })]);
    });
    const filter = page.getByRole("switch", { name: "widget_admin_overview_only_active" });
    await userEvent.click(filter);
    await userEvent.click(page.getByRole("button", { name: "widget_admin_pause" }));
    await userEvent.click(
      page.getByRole("alertdialog").getByRole("button", { name: "widget_admin_pause" })
    );
    await expect
      .element(page.getByRole("heading", { name: /Kontaktchatt/ }))
      .not.toBeInTheDocument();
    await expect.element(filter).toHaveFocus();
  });

  test("requires confirmation of the reviewed item from the overview", async () => {
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => (finish = resolve));
    const activate = vi.fn(() => pending);
    renderList([item({ status: "paused", revision: 12 })], { activate });
    await userEvent.click(page.getByRole("button", { name: "widget_admin_resume" }));
    expect(activate).not.toHaveBeenCalled();
    const confirm = page.getByRole("button", { name: "widget_admin_review_confirm" });
    await userEvent.click(confirm);
    await expect.element(confirm).toHaveAttribute("aria-busy", "true");
    await expect.element(confirm).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(activate).toHaveBeenCalledOnce();
    expect(activate).toHaveBeenCalledWith({ id: "w1", revision: 12, access_fingerprint: "abc" });
    finish();
    await expect.element(page.getByRole("alertdialog")).not.toBeInTheDocument();
  });
  test("a small remaining balance can already block the next question", async () => {
    renderList([item({ budget_used_today: 400, budget_allows_question: false })]);
    await expect.element(page.getByText("widget_admin_overview_budget_stopped")).toBeVisible();
  });

  test("opens the selected widget when two cards share an assistant", async () => {
    renderList([
      item({ id: "first", name: "Live" }),
      item({ id: "second", name: "New", status: "draft" })
    ]);
    for (const [name, id] of [
      ["Live", "first"],
      ["New", "second"]
    ]) {
      await expect
        .element(page.getByRole("link", { name, exact: true }))
        .toHaveAttribute("href", `/spaces/s1/assistants/a1/widget?widget=${id}`);
    }
  });
  test.each(["draft", "paused"] as const)(
    "describes future specialist access before activating a %s widget",
    async (status) => {
      renderList([item({ status })]);
      const name = status === "paused" ? "widget_admin_resume" : "widget_admin_activate";
      await expect
        .element(page.getByRole("button", { name }))
        .toHaveAccessibleDescription("widget_admin_visitor_access_specialists");
    }
  );

  test("an active widget that is not serving as configured is flagged on its card", async () => {
    renderList([item({ activation_blockers: ["target_not_published"] })]);
    await expect
      .element(
        page.getByText(
          "widget_admin_overview_active_issues(widget_admin_blocker_target_not_published)"
        )
      )
      .toBeVisible();
    await expect.element(page.getByRole("button", { name: "widget_admin_pause" })).toBeEnabled();
  });

  test("one allowed site is counted in the singular", async () => {
    renderList([
      item({}),
      item({ id: "w2", name: "Bygglov", allowed_origins: ["https://a.se", "https://b.se"] })
    ]);
    await expect.element(page.getByText(/widget_admin_overview_origins_one/)).toBeVisible();
    await expect.element(page.getByText(/widget_admin_overview_origins\(2\)/)).toBeVisible();
  });

  test("names the MCP servers outside Eneo a widget reaches", async () => {
    renderList([item({ access_review: reviewWithServers("Ärendesystemet", "Bokningen") })]);
    await expect
      .element(page.getByText("widget_admin_overview_external_tools(Ärendesystemet, Bokningen)"))
      .toBeVisible();
  });

  test("a healthy active widget has no warning, and each card is a heading", async () => {
    renderList([item({}), item({ id: "w2", name: "Bygglov", status: "paused" })]);
    expect(document.body.textContent).not.toContain("widget_admin_overview_active_issues");
    await expect
      .element(page.getByRole("heading", { level: 2, name: /Kontaktchatt/ }))
      .toBeVisible();
    await expect.element(page.getByRole("heading", { level: 2, name: /Bygglov/ })).toBeVisible();
  });
});
