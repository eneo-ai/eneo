import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { EneoError, type Widget, type WidgetPolicy, type WidgetUpdate } from "@eneo/eneo-js";
import { describe, expect, test, vi } from "vitest";
import "../../../../app.css";

vi.mock("$lib/paraglide/messages", () => ({
  m: new Proxy<Record<string, (params?: Record<string, string>) => string>>(
    {},
    {
      get: (_target, key) => (params?: Record<string, string>) =>
        params ? `${String(key)}(${Object.values(params).join("|")})` : String(key)
    }
  )
}));

import { accessReview, reviewedWidget } from "./widgetReviewFixture";
import WidgetRulesFields from "./WidgetRulesFields.svelte";
import { WidgetAutosave } from "./widgetAutosave.svelte";

function widget(overrides: Partial<Widget> = {}): Widget {
  return reviewedWidget({ id: "w1", name: "Chatt", status: "draft", ...overrides });
}

const policy: WidgetPolicy = {
  max_daily_token_budget: 5000,
  min_retention_days: 7,
  max_retention_days: 90,
  allow_bot_protection_none: false,
  allow_external_tools: true,
  allow_web_search: true,
  require_admin_approval: false,
  require_access_approval: false
};

type Save = (update: WidgetUpdate) => Promise<Widget>;

function setup(
  start: Widget,
  save: Save = vi.fn(async (update: WidgetUpdate) => widget(update as Partial<Widget>)),
  rules: WidgetPolicy | null = policy,
  canPublish = true
) {
  const autosave = new WidgetAutosave(start, save, { delay: 10 });
  render(WidgetRulesFields, { autosave, policy: rules, canPublish });
  return { autosave, save };
}

describe("WidgetRulesFields governed settings", () => {
  test("per-visitor and shared IP limits are saved independently", async () => {
    const { save } = setup(widget());
    const limit = page.getByLabelText("widget_admin_messages_per_visitor", { exact: true });
    await userEvent.fill(limit, "101");
    await userEvent.tab();
    await expect.element(limit).toHaveAttribute("aria-invalid", "true");
    expect(save).not.toHaveBeenCalled();
    await userEvent.fill(limit, "1");
    await userEvent.tab();
    await vi.waitFor(() =>
      expect(save).toHaveBeenCalledWith(
        expect.objectContaining({
          limits: expect.objectContaining({
            messages_per_visitor_10min: 1,
            messages_per_ip_hour: 60
          })
        })
      )
    );
  });

  test("the server's zero-day cap applies even if the policy cannot be loaded", async () => {
    setup(widget({ access_review: { ...accessReview(), retention_days: 0 } }), undefined, null);
    await expect
      .element(page.getByLabelText("widget_admin_max_turns", { exact: true }))
      .toBeDisabled();
    await expect.element(page.getByRole("switch")).toBeDisabled();
  });

  test("zero retention disables turns and feedback without overwriting them", async () => {
    setup(widget({ privacy: { retention_days: 30, store_feedback_text: true } }), undefined, null);
    const turns = page.getByLabelText("widget_admin_max_turns", { exact: true });
    const feedback = page.getByRole("switch");
    await userEvent.fill(retention(), "0");
    await userEvent.tab();
    await expect.element(turns).toBeDisabled();
    await expect.element(feedback).toBeDisabled();
    await userEvent.fill(retention(), "14");
    await userEvent.tab();
    await expect.element(turns).toBeEnabled();
    await expect.element(turns).toHaveValue(30);
    await expect.element(feedback).toBeEnabled();
    await expect.element(feedback).toBeChecked();
  });

  test("an editor without publication rights cannot change protected live settings", async () => {
    setup(widget({ status: "active" }), undefined, policy, false);
    await expect
      .element(page.getByRole("note"))
      .toHaveTextContent("widget_admin_governed_while_active");
    await expect.element(origins()).toBeDisabled();
    await expect.element(retention()).toBeDisabled();
    await expect.element(page.getByRole("switch")).toBeDisabled();
    // A locked field says why when it is reached.
    for (const field of [
      origins(),
      retention(),
      page.getByRole("switch"),
      page.getByLabelText("widget_admin_bot_protection", { exact: true })
    ]) {
      await expect.element(field).toHaveAccessibleDescription(/widget_admin_governed_while_active/);
    }
    // The budget is policy-capped at run time and stays editable.
    await expect.element(budget()).toBeEnabled();
    await expect
      .element(budget())
      .not.toHaveAccessibleDescription(/widget_admin_governed_while_active/);
  });

  test("an admin, or anyone on a draft, edits every rule", async () => {
    setup(widget({ status: "active" }), undefined, policy, true);
    await expect.element(origins()).toBeEnabled();
    expect(page.getByRole("note").elements()).toHaveLength(0);
  });

  test("a non-admin edits the rules of a draft", async () => {
    setup(widget(), undefined, policy, false);
    await expect.element(origins()).toBeEnabled();
    await expect.element(retention()).toBeEnabled();
  });
});

const origins = () => page.getByLabelText("widget_admin_allowed_origins", { exact: true });
const budget = () => page.getByLabelText("widget_admin_daily_budget", { exact: true });
const retention = () => page.getByLabelText("widget_admin_retention", { exact: true });

describe("WidgetRulesFields origins", () => {
  test("a pasted page address is flagged at the field and never sent", async () => {
    const save = vi.fn(async (update: WidgetUpdate) => widget(update as Partial<Widget>));
    const { autosave } = setup(widget(), save);
    await userEvent.fill(origins(), "https://www.kommun.se\nhttps://www.kommun.se/kontakt");
    await userEvent.tab();

    await expect.element(origins()).toHaveAttribute("aria-invalid", "true");
    await expect
      .element(origins())
      .toHaveAccessibleDescription(
        /widget_admin_origins_invalid\(https:\/\/www.kommun.se\/kontakt\)/
      );
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(save).not.toHaveBeenCalled();
    // The valid new line is held back with the bad one: leaving must ask first.
    expect(autosave.stranded).toBe(true);

    await userEvent.fill(origins(), "HTTPS://WWW.Kommun.se/\nhttps://*.kommun.se");
    await userEvent.tab();
    await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save).toHaveBeenCalledWith({
      allowed_origins: ["https://www.kommun.se", "https://*.kommun.se"],
      revision: 0
    });
    // Settled on the canonical form the server stores.
    await expect.element(origins()).toHaveValue("https://www.kommun.se\nhttps://*.kommun.se");
    await expect.element(origins()).toHaveAttribute("aria-invalid", "false");
    expect(autosave.stranded).toBe(false);
  });

  test("rejects a top-level wildcard until a valid website is entered", async () => {
    const save = vi.fn(async (update: WidgetUpdate) => widget(update as Partial<Widget>));
    const { autosave } = setup(widget({ allowed_origins: ["https://www.kommun.se"] }), save);
    await userEvent.fill(origins(), "https://*.se");
    await userEvent.tab();
    await expect.element(origins()).toHaveAccessibleDescription(/widget_admin_origins_invalid/);
    expect(autosave.stranded).toBe(true);
    expect(save).not.toHaveBeenCalled();

    await userEvent.fill(origins(), "https://*.kommun.se");
    await userEvent.tab();
    await vi.waitFor(() =>
      expect(save).toHaveBeenCalledWith({ allowed_origins: ["https://*.kommun.se"], revision: 0 })
    );
    await expect.element(origins()).toHaveAttribute("aria-invalid", "false");
  });

  test("follows the saved list after a reload instead of keeping a stale copy", async () => {
    const { autosave } = setup(widget());
    await expect.element(origins()).toHaveValue("https://www.kommun.se");
    autosave.reload(widget({ allowed_origins: ["https://www.kommun.se", "https://annan.se"] }));
    await expect.element(origins()).toHaveValue("https://www.kommun.se\nhttps://annan.se");
  });

  test("a list the server refuses stays with its reason while other rules keep saving", async () => {
    const save = vi
      .fn()
      .mockRejectedValueOnce(
        new EneoError("refused", "RESPONSE", 422, 0, {
          detail: [{ loc: ["body", "allowed_origins"], type: "value_error", msg: "Invalid value" }]
        })
      )
      .mockImplementation(async (update: WidgetUpdate) => widget(update as Partial<Widget>));
    setup(widget(), save);

    await userEvent.fill(origins(), "https://ny.kommun.se");
    await userEvent.tab();
    await expect.element(origins()).toHaveAccessibleDescription(/widget_admin_origins_refused/);
    await expect.element(origins()).toHaveValue("https://ny.kommun.se");

    await userEvent.fill(budget(), "3000");
    await userEvent.tab();
    await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save).toHaveBeenLastCalledWith({
      limits: expect.objectContaining({ daily_token_budget: 3000 }),
      revision: 0
    });
    await expect.element(origins()).toHaveAccessibleDescription(/widget_admin_origins_refused/);
  });

  test("a live widget's list cannot be emptied: it stays in the field and is not sent", async () => {
    const save = vi.fn(async (update: WidgetUpdate) => widget(update as Partial<Widget>));
    setup(widget({ status: "active" }), save);

    await userEvent.clear(origins());
    await userEvent.tab();

    await expect.element(origins()).toHaveValue("");
    await expect
      .element(origins())
      .toHaveAccessibleDescription(/widget_admin_blocker_allowed_origins_empty/);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(save).not.toHaveBeenCalled();
  });

  test("a list emptied on a live widget is sent once the widget is paused", async () => {
    const save = vi.fn(async (update: WidgetUpdate) => widget(update as Partial<Widget>));
    const { autosave } = setup(widget({ status: "active" }), save);
    await userEvent.clear(origins());
    await userEvent.tab();
    expect(autosave.stranded).toBe(true);

    autosave.replace(widget({ status: "paused", revision: 1 }));
    await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save).toHaveBeenCalledWith({ allowed_origins: [], revision: 1 });
    await vi.waitFor(() => expect(autosave.unsaved).toBe(false));
    await expect.element(origins()).toHaveValue("");
  });
});

describe("WidgetRulesFields policy", () => {
  test("an empty retention field stays unsaved even when zero is allowed", async () => {
    const save = vi.fn(async (update: WidgetUpdate) => widget(update as Partial<Widget>));
    const { autosave } = setup(widget(), save, null);

    await userEvent.clear(retention());
    await userEvent.tab();

    await expect.element(retention()).toHaveAttribute("aria-invalid", "true");
    await expect
      .element(retention())
      .toHaveAccessibleDescription(/widget_admin_value_out_of_range/);
    expect((retention().element() as HTMLInputElement).value).toBe("");
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(save).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(autosave.stranded).toBe(true));

    await userEvent.fill(retention(), "0");
    await userEvent.tab();
    await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save).toHaveBeenCalledWith({
      privacy: expect.objectContaining({ retention_days: 0 }),
      revision: 0
    });
    await expect.element(retention()).toHaveAttribute("aria-invalid", "false");
    await vi.waitFor(() => expect(autosave.stranded).toBe(false));
  });

  describe("a shorter retention, which deletes conversations", () => {
    const warning = () => page.getByRole("alert");

    test("uses the API default when the stored period is absent", async () => {
      const { autosave } = setup(widget({ status: "active", privacy: {}, access_review: null }));
      await expect.element(retention()).toHaveValue(30);
      await userEvent.fill(retention(), "14");
      await userEvent.tab();
      await expect.element(warning()).toHaveTextContent("widget_admin_retention_shorter_warning");
      expect(autosave.hasPending).toBe(false);
    });

    test("waits for confirmation on a widget that has been live", async () => {
      const { autosave, save } = setup(widget({ status: "paused" }));
      await userEvent.fill(retention(), "14");
      await userEvent.tab();

      await expect.element(warning()).toHaveTextContent("widget_admin_retention_shorter_warning");
      await vi.waitFor(() => expect(autosave.stranded).toBe(true));
      expect(autosave.widget.privacy.retention_days).toBe(30);

      await page.getByRole("button", { name: "widget_admin_retention_shorter_save" }).click();
      await vi.waitFor(() =>
        expect(save).toHaveBeenCalledWith({
          privacy: expect.objectContaining({ retention_days: 14 }),
          revision: 0
        })
      );
      await expect.element(warning()).not.toBeInTheDocument();
      await expect.element(retention()).toHaveFocus();
    });

    test("goes back to the saved value when it is cancelled", async () => {
      const { autosave } = setup(widget({ status: "active" }));
      await userEvent.fill(retention(), "14");
      await userEvent.tab();
      await page.getByRole("button", { name: "cancel" }).click();

      await expect.element(retention()).toHaveValue(30);
      await expect.element(retention()).toHaveFocus();
      expect(autosave.unsaved).toBe(false);
    });

    test("saves at once on a draft, which has had no visitors", async () => {
      const { save } = setup(widget());
      await userEvent.fill(retention(), "14");
      await userEvent.tab();
      await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(1));
      await expect.element(warning()).not.toBeInTheDocument();
    });

    test("lets go of the warning when a longer period is typed instead", async () => {
      const { save } = setup(widget({ status: "active" }));
      await userEvent.fill(retention(), "14");
      await userEvent.tab();
      await expect.element(warning()).toBeVisible();
      await userEvent.fill(retention(), "45");
      // Gone while the field still has focus: a press on Cancel would first save 45.
      await expect.element(warning()).not.toBeInTheDocument();
      expect(save).not.toHaveBeenCalled();
      await userEvent.tab();
      await vi.waitFor(() =>
        expect(save).toHaveBeenCalledWith({
          privacy: expect.objectContaining({ retention_days: 45 }),
          revision: 0
        })
      );
      await expect.element(warning()).not.toBeInTheDocument();
      expect(document.activeElement).not.toBe(document.body);
    });

    test.each(["9999", ""])("cannot be confirmed once the field holds %j", async (typed) => {
      setup(widget({ status: "active" }));
      await userEvent.fill(retention(), "14");
      await userEvent.tab();
      await expect.element(warning()).toHaveTextContent("widget_admin_retention_shorter_warning");
      await userEvent.fill(retention(), typed);
      await userEvent.tab();
      await expect
        .element(page.getByRole("button", { name: "widget_admin_retention_shorter_save" }))
        .not.toBeInTheDocument();
      await expect.element(retention()).toHaveAttribute("aria-invalid", "true");
      expect(document.activeElement).not.toBe(document.body);
    });
  });

  test("an editor is held to the organisation's limits before saving", async () => {
    const save = vi.fn();
    setup(widget(), save);
    await userEvent.fill(budget(), "6000");
    await userEvent.tab();
    await expect.element(budget()).toHaveAttribute("aria-invalid", "true");
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(save).not.toHaveBeenCalled();

    const protection = page.getByLabelText("widget_admin_bot_protection", { exact: true });
    await expect
      .element(protection)
      .toHaveAccessibleDescription("widget_admin_blocker_bot_protection");
  });

  test.each([
    ["an older, looser policy", { ...policy, max_daily_token_budget: 3_000_000_000 }],
    ["no readable policy", null]
  ])("a budget above the API's ceiling stays in the field under %s", async (_case, rules) => {
    const save = vi.fn(async (update: WidgetUpdate) => widget(update as Partial<Widget>));
    setup(widget(), save, rules);
    await userEvent.fill(budget(), "2000000001");
    await userEvent.tab();
    await expect.element(budget()).toHaveAttribute("aria-invalid", "true");
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(save).not.toHaveBeenCalled();

    await userEvent.fill(budget(), "2000000000");
    await userEvent.tab();
    await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save).toHaveBeenCalledWith({
      limits: expect.objectContaining({ daily_token_budget: 2_000_000_000 }),
      revision: 0
    });
  });

  test("a saved value outside a tightened policy is flagged at its field", async () => {
    setup(widget({ activation_blockers: ["daily_token_budget_exceeds_policy"] }));
    await expect.element(budget()).toHaveAttribute("aria-invalid", "true");
    await expect
      .element(budget())
      .toHaveAccessibleDescription(/widget_admin_blocker_budget_policy/);
  });

  test("a forbidden 'none' is explained once, not as a hint and an error both", async () => {
    setup(
      widget({
        bot_protection: "none",
        activation_blockers: ["bot_protection_none_not_allowed"]
      })
    );
    const protection = page.getByLabelText("widget_admin_bot_protection", { exact: true });
    await expect.element(protection).toHaveAttribute("aria-invalid", "true");
    await expect
      .element(protection)
      .toHaveAccessibleDescription("widget_admin_blocker_bot_protection");
  });

  test("each card title is a section heading", async () => {
    setup(widget());
    for (const name of [
      "widget_admin_placement",
      "widget_admin_limits",
      "widget_admin_privacy",
      "widget_admin_protection"
    ]) {
      await expect.element(page.getByRole("heading", { level: 2, name })).toBeVisible();
    }
  });
});
