// @vitest-environment jsdom
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useSyncExternalStore, type Ref } from "react";
import { renderInApp } from "@/test/render";
import { WidgetAutosave } from "./autosave";
import { accessReview, reviewedWidget as widget } from "./org/fixtures";
import { WidgetRulesFields } from "./widget-rules-fields";

// Astryx's NumberInput clamps what is typed to its range before it reports
// it; this stand-in reports the raw number, so the field's own out-of-range
// handling can be exercised.
vi.mock("@astryxdesign/core/NumberInput", () => ({
  NumberInput: ({
    ref,
    label,
    value,
    onChange,
    status,
    isDisabled
  }: {
    ref?: Ref<HTMLInputElement>;
    label: string;
    value: number;
    onChange: (value: number | null) => void;
    status?: { message: string };
    isDisabled?: boolean;
  }) => (
    <label>
      {label}
      <input
        ref={ref}
        type="number"
        value={value}
        aria-invalid={status ? true : undefined}
        aria-disabled={isDisabled ? true : undefined}
        readOnly={isDisabled}
        onChange={(event) =>
          onChange(event.target.value === "" ? null : Number(event.target.value))
        }
      />
      {status && <span>{status.message}</span>}
    </label>
  )
}));

/** The rules fields as the editor mounts them: state read from the store. */
function Rules({ autosave, canPublish }: { autosave: WidgetAutosave; canPublish?: boolean }) {
  const state = useSyncExternalStore(
    autosave.subscribe,
    autosave.getSnapshot,
    autosave.getSnapshot
  );
  return (
    <WidgetRulesFields
      autosave={autosave}
      state={state}
      policy={null}
      canPublish={canPublish ?? true}
    />
  );
}

afterEach(() => vi.restoreAllMocks());

describe("WidgetRulesFields", () => {
  it("keeps the shared IP limit when changing the visitor limit", async () => {
    const save = vi.fn(async (update: Record<string, unknown>) => ({ ...widget(), ...update }));
    const autosave = new WidgetAutosave(widget(), save, { delay: 10 });
    renderInApp(<Rules autosave={autosave} />);
    const rate = screen.getByRole("spinbutton", { name: "Meddelanden per besökare på 10 minuter" });
    fireEvent.change(rate, { target: { value: "101" } });
    expect(autosave.unsaved).toBe(true);
    fireEvent.change(rate, { target: { value: "1" } });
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
    fireEvent.change(retention, { target: { value: "0" } });
    expect(turns().getAttribute("aria-disabled")).toBe("true");
    expect(feedback.getAttribute("aria-disabled")).toBe("true");
    fireEvent.change(retention, { target: { value: "14" } });
    expect(turns().getAttribute("aria-disabled")).toBeNull();
    expect((turns() as HTMLInputElement).value).toBe("20");
    expect(feedback.getAttribute("aria-disabled")).toBeNull();
    expect(autosave.widget.privacy.store_feedback_text).toBe(true);
    expect((feedback as HTMLInputElement).checked).toBe(true);
  });

  it("holds an out-of-range number without re-rendering without end, and lets it go once corrected", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const save = vi.fn(async (update: Record<string, unknown>) => ({ ...widget(), ...update }));
    const autosave = new WidgetAutosave(widget(), save, { delay: 10 });
    renderInApp(<Rules autosave={autosave} />);

    const budget = screen.getByRole("spinbutton", { name: "Daglig tokenbudget" });
    fireEvent.change(budget, { target: { value: "5" } });
    expect(await screen.findByText(/Ange ett heltal mellan/)).toBeTruthy();
    expect(autosave.hasDrafts).toBe(true);
    expect(save).not.toHaveBeenCalled();

    fireEvent.change(budget, { target: { value: "2000" } });
    await waitFor(() => expect(screen.queryByText(/Ange ett heltal mellan/)).toBeNull());
    expect(autosave.hasDrafts).toBe(false);
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith(
        expect.objectContaining({ limits: expect.objectContaining({ daily_token_budget: 2000 }) })
      )
    );
    expect(consoleError.mock.calls.flat().join(" ")).not.toContain("Maximum update depth");
  });

  describe("a shorter retention, which deletes conversations", () => {
    function shorten(status: "draft" | "active" | "paused") {
      const start = widget({ status });
      const save = vi.fn(async (update: Record<string, unknown>) => ({ ...start, ...update }));
      const autosave = new WidgetAutosave(start, save, { delay: 10 });
      renderInApp(<Rules autosave={autosave} />);
      const { retention } = governedFields();
      fireEvent.change(retention, { target: { value: "14" } });
      return { autosave, save, retention: retention as HTMLInputElement };
    }
    const saved = (days: number) =>
      expect.objectContaining({ privacy: expect.objectContaining({ retention_days: days }) });

    it("uses the API default when the stored period is absent", () => {
      const start = widget({ status: "active", privacy: {}, access_review: null });
      const autosave = new WidgetAutosave(start, vi.fn());
      renderInApp(<Rules autosave={autosave} />);
      const { retention } = governedFields();
      expect((retention as HTMLInputElement).value).toBe("30");
      fireEvent.change(retention, { target: { value: "14" } });
      expect(screen.getByRole("alert").textContent).toContain("raderas permanent");
      expect(autosave.hasPending).toBe(false);
    });

    it("waits for confirmation on a widget that has been live", async () => {
      const { autosave, save, retention } = shorten("paused");
      expect(screen.getByRole("alert").textContent).toContain("raderas permanent");
      expect(retention.value).toBe("14");
      expect(autosave.stranded).toBe(true);
      expect(autosave.widget.privacy.retention_days).toBe(30);

      const confirm = screen.getByRole("button", { name: "Spara kortare tid" });
      confirm.focus();
      fireEvent.click(confirm);
      await waitFor(() => expect(save).toHaveBeenCalledWith(saved(14)));
      expect(screen.queryByRole("alert")).toBeNull();
      await waitFor(() => expect(document.activeElement).toBe(retention));
    });

    it("goes back to the saved value when it is cancelled", () => {
      const { autosave, retention } = shorten("active");
      fireEvent.click(screen.getByRole("button", { name: "Avbryt" }));
      expect(retention.value).toBe("30");
      expect(screen.queryByRole("alert")).toBeNull();
      expect(autosave.unsaved).toBe(false);
    });

    it("saves at once on a draft, which has had no visitors", async () => {
      const { save } = shorten("draft");
      expect(screen.queryByRole("alert")).toBeNull();
      await waitFor(() => expect(save).toHaveBeenCalledWith(saved(14)));
    });

    it("lets go of the warning when a longer period is typed instead", async () => {
      const { save, retention } = shorten("active");
      fireEvent.change(retention, { target: { value: "45" } });
      expect(screen.queryByRole("alert")).toBeNull();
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
