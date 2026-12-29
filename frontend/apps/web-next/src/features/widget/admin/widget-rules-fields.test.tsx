// @vitest-environment jsdom
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useSyncExternalStore } from "react";
import { renderInApp } from "@/test/render";
import { WidgetAutosave } from "./autosave";
import { accessReview, policy as orgPolicy, reviewedWidget as widget } from "./org/fixtures";
import type { WidgetPolicy } from "./queries";
import { WidgetRulesFields } from "./widget-rules-fields";

/** The rules fields as the editor mounts them: state read from the store. */
function Rules({
  autosave,
  policy = null,
  canPublish
}: {
  autosave: WidgetAutosave;
  policy?: WidgetPolicy | null;
  canPublish?: boolean;
}) {
  const state = useSyncExternalStore(
    autosave.subscribe,
    autosave.getSnapshot,
    autosave.getSnapshot
  );
  return (
    <WidgetRulesFields
      autosave={autosave}
      state={state}
      policy={policy}
      canPublish={canPublish ?? true}
    />
  );
}

/** Types a number and leaves the field, which is when it is committed. */
function enter(field: HTMLElement, value: string) {
  fireEvent.focus(field);
  fireEvent.change(field, { target: { value } });
  fireEvent.blur(field);
}

afterEach(() => vi.restoreAllMocks());

describe("WidgetRulesFields", () => {
  it("keeps the shared IP limit when changing the visitor limit", async () => {
    const save = vi.fn(async (update: Record<string, unknown>) => ({ ...widget(), ...update }));
    const autosave = new WidgetAutosave(widget(), save, { delay: 10 });
    renderInApp(<Rules autosave={autosave} />);
    const rate = screen.getByRole("spinbutton", { name: "Meddelanden per besökare på 10 minuter" });
    enter(rate, "101");
    expect(autosave.unsaved).toBe(true);
    enter(rate, "1");
    await waitFor(() =>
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
  it("uses the reviewed zero-day cap when policy is unavailable", () => {
    const start = widget({ access_review: { ...accessReview(), retention_days: 0 } });
    renderInApp(<Rules autosave={new WidgetAutosave(start, vi.fn())} />);
    expect(
      screen
        .getByRole("spinbutton", { name: /Maximalt antal frågor/ })
        .getAttribute("aria-disabled")
    ).toBe("true");
    expect(governedFields().feedback.getAttribute("aria-disabled")).toBe("true");
  });

  it("keeps previous turns and feedback while retention is zero", async () => {
    const start = widget({ privacy: { retention_days: 30, store_feedback_text: true } });
    const autosave = new WidgetAutosave(
      start,
      vi.fn(async (update: Record<string, unknown>) => ({ ...start, ...update })),
      { delay: 10 }
    );
    renderInApp(<Rules autosave={autosave} />);
    const turns = () => screen.getByRole("spinbutton", { name: /Maximalt antal frågor/ });
    const { retention, feedback } = governedFields();
    enter(turns(), "101");
    expect(autosave.hasDrafts).toBe(true);
    enter(retention, "0");
    expect(turns().getAttribute("aria-disabled")).toBe("true");
    expect(feedback.getAttribute("aria-disabled")).toBe("true");
    // Nobody could correct a number that a disabled field rejects.
    expect(turns().getAttribute("aria-invalid")).not.toBe("true");
    expect(autosave.hasDrafts).toBe(false);
    enter(retention, "14");
    expect(turns().getAttribute("aria-disabled")).toBeNull();
    expect((turns() as HTMLInputElement).value).toBe("20");
    expect(feedback.getAttribute("aria-disabled")).toBeNull();
    expect(autosave.widget.privacy.store_feedback_text).toBe(true);
    expect((feedback as HTMLInputElement).checked).toBe(true);
  });

  // The nearest number allowed is not what anyone asked for.
  it.each([
    ["Daglig tokenbudget", "5"],
    ["Meddelanden per besökare på 10 minuter", "101"],
    ["Meddelanden per IP-adress och timme", "0"],
    ["Maximal frågelängd", "9000"],
    ["Maximalt antal frågor per konversation", "101"],
    ["Lagringstid i dagar", "4000"]
  ])("%s keeps %s, outside its range, in the field and saves nothing", async (name, typed) => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const save = vi.fn(async (update: Record<string, unknown>) => ({ ...widget(), ...update }));
    const autosave = new WidgetAutosave(widget(), save, { delay: 10 });
    renderInApp(<Rules autosave={autosave} />);
    const field = screen.getByRole<HTMLInputElement>("spinbutton", { name });
    const saved = field.value;

    enter(field, typed);
    expect(field.value).toBe(typed);
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(autosave.stranded).toBe(true);
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(save).not.toHaveBeenCalled();

    enter(field, saved);
    expect(field.getAttribute("aria-invalid")).not.toBe("true");
    expect(autosave.unsaved).toBe(false);
    // Holding a field once rendered the form without end.
    expect(consoleError.mock.calls.flat().join(" ")).not.toContain("Maximum update depth");
  });

  it("saves a refused number the organisation now allows once it is confirmed", async () => {
    const save = vi.fn(async (update: Record<string, unknown>) => ({ ...widget(), ...update }));
    const autosave = new WidgetAutosave(widget(), save, { delay: 10 });
    const allowing = (max_daily_token_budget: number) => ({ ...orgPolicy, max_daily_token_budget });
    const { rerender } = renderInApp(<Rules autosave={autosave} policy={allowing(600_000)} />);
    const { budget } = governedFields();
    enter(budget, "700000");
    expect(autosave.stranded).toBe(true);

    // As when an administrator raises it in another tab, and this one reads it again.
    rerender(<Rules autosave={autosave} policy={allowing(800_000)} />);
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(save).not.toHaveBeenCalled();
    expect(autosave.stranded).toBe(true);

    fireEvent.focus(budget);
    fireEvent.keyDown(budget, { key: "Enter" });
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith(
        expect.objectContaining({
          limits: expect.objectContaining({ daily_token_budget: 700_000 })
        })
      )
    );
    expect(autosave.hasDrafts).toBe(false);
  });

  describe("a shorter retention, which deletes conversations", () => {
    function shorten(status: "draft" | "active" | "paused") {
      const start = widget({ status });
      const save = vi.fn(async (update: Record<string, unknown>) => ({ ...start, ...update }));
      const autosave = new WidgetAutosave(start, save, { delay: 10 });
      renderInApp(<Rules autosave={autosave} />);
      const { retention } = governedFields();
      enter(retention, "14");
      return { autosave, save, retention: retention as HTMLInputElement };
    }
    const saved = (days: number) =>
      expect.objectContaining({ privacy: expect.objectContaining({ retention_days: days }) });
    /** The alert that asks first. */
    const question = () =>
      screen
        .queryAllByRole("alert")
        .find((alert) => alert.textContent?.includes("raderas permanent"));

    it("uses the API default when the stored period is absent", () => {
      const start = widget({ status: "active", privacy: {}, access_review: null });
      const autosave = new WidgetAutosave(start, vi.fn());
      renderInApp(<Rules autosave={autosave} />);
      const { retention } = governedFields();
      expect((retention as HTMLInputElement).value).toBe("30");
      enter(retention, "14");
      expect(question()).toBeTruthy();
      expect(autosave.hasPending).toBe(false);
    });

    it("waits for confirmation on a widget that has been live", async () => {
      const { autosave, save, retention } = shorten("paused");
      expect(question()).toBeTruthy();
      expect(retention.value).toBe("14");
      expect(autosave.stranded).toBe(true);
      expect(autosave.widget.privacy.retention_days).toBe(30);

      const confirm = screen.getByRole("button", { name: "Spara kortare tid" });
      confirm.focus();
      fireEvent.click(confirm);
      await waitFor(() => expect(save).toHaveBeenCalledWith(saved(14)));
      expect(question()).toBeUndefined();
      await waitFor(() => expect(document.activeElement).toBe(retention));
    });

    it("goes back to the saved value when it is cancelled", () => {
      const { autosave, retention } = shorten("active");
      fireEvent.click(screen.getByRole("button", { name: "Avbryt" }));
      expect(retention.value).toBe("30");
      expect(question()).toBeUndefined();
      expect(autosave.unsaved).toBe(false);
    });

    it("saves at once on a draft, which has had no visitors", async () => {
      const { save } = shorten("draft");
      expect(question()).toBeUndefined();
      await waitFor(() => expect(save).toHaveBeenCalledWith(saved(14)));
    });

    it("lets go of the warning when a longer period is typed instead", async () => {
      const { save, retention } = shorten("active");
      enter(retention, "45");
      expect(question()).toBeUndefined();
      await waitFor(() => expect(save).toHaveBeenCalledWith(saved(45)));
    });
  });
});

const GOVERNED =
  "Din organisation kräver att en administratör ändrar tillåtna webbplatser, integritet och botskydd när widgeten är aktiv. Pausa widgeten för att ändra dem själv.";

/** The protected fields, then a limit that any editor can change. */
function governedFields() {
  return {
    origins: screen.getByRole("textbox", { name: "Webbplatser som får bädda in chatten" }),
    retention: screen.getByRole("spinbutton", { name: "Lagringstid i dagar" }),
    feedback: screen.getByRole("switch", { name: /^Spara fritextåterkoppling/ }),
    protection: screen.getByRole("combobox", { name: /^Botskydd/ }),
    budget: screen.getByRole("spinbutton", { name: "Daglig tokenbudget" })
  };
}

describe("WidgetRulesFields governed settings", () => {
  it("an editor without publication rights cannot change protected live settings", async () => {
    const save = vi.fn(async (update: Record<string, unknown>) => ({ ...widget(), ...update }));
    const autosave = new WidgetAutosave(widget({ status: "active" }), save, { delay: 10 });
    renderInApp(<Rules autosave={autosave} canPublish={false} />);

    expect(screen.getByRole("note").textContent).toBe(GOVERNED);
    const { origins, retention, feedback, protection, budget } = governedFields();
    for (const field of [origins, retention, feedback, protection]) {
      expect(field.getAttribute("aria-disabled")).toBe("true");
    }
    // The budget is capped by the policy at run time and stays the editor's.
    expect(budget.getAttribute("aria-disabled")).toBeNull();

    fireEvent.click(feedback);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(save).not.toHaveBeenCalled();
  });

  it.each([
    { case: "an admin on an active widget", status: "active", canPublish: true },
    { case: "an editor on a draft", status: "draft", canPublish: false }
  ] as const)("$case edits every rule", ({ status, canPublish }) => {
    const autosave = new WidgetAutosave(widget({ status }), vi.fn(), { delay: 10 });
    renderInApp(<Rules autosave={autosave} canPublish={canPublish} />);
    expect(screen.queryByRole("note")).toBeNull();
    for (const field of Object.values(governedFields())) {
      expect(field.getAttribute("aria-disabled")).toBeNull();
    }
  });
});

describe("WidgetRulesFields allowed websites", () => {
  it("rejects a top-level wildcard until a valid website is entered", async () => {
    const save = vi.fn(async (update: Record<string, unknown>) => ({ ...widget(), ...update }));
    const autosave = new WidgetAutosave(widget(), save, { delay: 10 });
    renderInApp(<Rules autosave={autosave} />);
    const origins = screen.getByRole("textbox", { name: "Webbplatser som får bädda in chatten" });
    fireEvent.change(origins, { target: { value: "https://*.se" } });
    fireEvent.blur(origins);
    expect(origins.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText(/Ingen giltig origin/)).toBeTruthy();
    expect(autosave.hasDrafts).toBe(true);
    expect(save).not.toHaveBeenCalled();

    fireEvent.change(origins, { target: { value: "https://*.kommun.se" } });
    fireEvent.blur(origins);
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith(
        expect.objectContaining({ allowed_origins: ["https://*.kommun.se"] })
      )
    );
  });
});
