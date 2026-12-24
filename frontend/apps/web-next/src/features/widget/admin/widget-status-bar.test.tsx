// @vitest-environment jsdom
import { accessReview, reviewedWidget } from "./org/fixtures";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { useSyncExternalStore } from "react";
import { describe, expect, it, vi } from "vitest";
import { renderInApp } from "@/test/render";
import { WidgetAutosave, type Widget } from "./autosave";
import { WidgetStatusBar } from "./widget-status-bar";

function widget(overrides: Partial<Widget> = {}): Widget {
  return reviewedWidget({ name: "Chatt", revision: 0, activated_at: null, ...overrides });
}

const live = (overrides: Partial<Widget> = {}) =>
  widget({
    status: "active",
    activated_at: "2026-09-01T00:00:00Z",
    ...overrides
  });

type Handlers = {
  onActivate: () => Promise<void>;
  onPause: () => Promise<void>;
};

/** The status bar as the editor mounts it: state read from the autosave store. */
function Bar({
  autosave,
  isAdmin,
  ...handlers
}: Handlers & { autosave: WidgetAutosave; isAdmin: boolean }) {
  const state = useSyncExternalStore(
    autosave.subscribe,
    autosave.getSnapshot,
    autosave.getSnapshot
  );
  const noop = async () => {};
  return (
    <WidgetStatusBar
      autosave={autosave}
      state={state}
      isAdmin={isAdmin}
      canPublish={isAdmin}
      {...handlers}
      onArchive={noop}
      onReload={noop}
    />
  );
}

function renderBar(
  current: Widget,
  {
    isAdmin = true,
    onActivate = vi.fn<Handlers["onActivate"]>(async () => {}),
    onPause = vi.fn<Handlers["onPause"]>(async () => {})
  }: Partial<Handlers> & { isAdmin?: boolean } = {}
) {
  const autosave = new WidgetAutosave(current, async () => current);
  renderInApp(
    <Bar autosave={autosave} isAdmin={isAdmin} onActivate={onActivate} onPause={onPause} />
  );
  return { autosave, onActivate, onPause };
}

/** Presses a button the way a pointer does: it takes focus, then the click. */
function press(button: HTMLElement) {
  button.focus();
  fireEvent.click(button);
}

describe("WidgetStatusBar activation notice", () => {
  it("does not describe automatic access when the organisation requires approval", () => {
    renderBar(widget({ status: "paused", access_review: accessReview([], true) }));
    const note = screen.getByText(/Kontrollera vilka källor/);
    expect(note.textContent).not.toMatch(/utan ny aktivering/);
    expect(
      screen.getByRole("button", { name: "Återuppta" }).getAttribute("aria-describedby")
    ).toContain(note.id);
  });
  it.each(["draft", "paused"] as const)("describes %s activation to an admin", (status) => {
    renderBar(widget({ status }));
    const note = screen.getByText(/Kontrollera vilka källor/);
    const action = screen.getByRole("button", {
      name: status === "draft" ? "Aktivera" : "Återuppta"
    });
    expect(note.textContent).toMatch(/anonyma besökare/);
    expect(note.id).toBeTruthy();
    expect(action.getAttribute("aria-describedby")?.split(" ")).toContain(note.id);
  });

  it.each([
    ["active", true],
    ["draft", false],
    ["paused", false]
  ] as const)("omits the activation notice for %s with admin=%s", (status, isAdmin) => {
    renderBar(widget({ status }), { isAdmin });
    expect(screen.queryByText(/Kontrollera vilka källor/)).toBeNull();
  });
});

describe("WidgetStatusBar save state", () => {
  it("does not say that everything is saved while a field holds a number it refused", async () => {
    const { autosave } = renderBar(widget());
    await act(async () => {
      autosave.patch({ name: "Fråga kommunen" });
      await autosave.flush();
    });
    expect(screen.getByText("Alla ändringar sparade")).toBeTruthy();

    act(() => autosave.markDraft("rule-budget", true));
    expect(screen.queryByText("Alla ändringar sparade")).toBeNull();
    act(() => autosave.markDraft("rule-budget", false));
    expect(screen.getByText("Alla ändringar sparade")).toBeTruthy();
  });
});

describe("WidgetStatusBar focus", () => {
  it.each([
    {
      action: "activating",
      from: widget(),
      button: "Aktivera",
      to: { status: "active", activated_at: "2026-09-01T00:00:00Z" },
      next: "Pausa"
    },
    {
      action: "pausing",
      from: live({ activation_blockers: [] }),
      button: "Pausa",
      to: { status: "paused" },
      next: "Återuppta"
    }
  ] as const)(
    "$action hands focus to the status heading, not to the button that takes its place",
    async ({ from, button, to, next }) => {
      const onActivate = vi.fn<Handlers["onActivate"]>();
      const onPause = vi.fn<Handlers["onPause"]>();
      const { autosave } = renderBar(from, { onActivate, onPause });
      const done = async () => autosave.replace({ ...from, ...to });
      onActivate.mockImplementation(done);
      onPause.mockImplementation(done);

      press(screen.getByRole("button", { name: button }));
      if (button === "Aktivera")
        press(await screen.findByRole("button", { name: "Godkänn och aktivera" }));
      await screen.findByRole("button", { name: next });
      await waitFor(() =>
        expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Status" }))
      );
    }
  );
});
