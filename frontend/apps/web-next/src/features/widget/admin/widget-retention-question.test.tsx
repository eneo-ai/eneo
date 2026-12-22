// @vitest-environment jsdom
import { fireEvent, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useSyncExternalStore } from "react";
import { renderInApp } from "@/test/render";
import { WidgetAutosave } from "./autosave";
import { reviewedWidget as widget } from "./org/fixtures";
import { WidgetRulesFields } from "./widget-rules-fields";

// With the real number field: widget-rules-fields.test.tsx replaces it.
function Rules({ autosave }: { autosave: WidgetAutosave }) {
  const state = useSyncExternalStore(
    autosave.subscribe,
    autosave.getSnapshot,
    autosave.getSnapshot
  );
  return <WidgetRulesFields autosave={autosave} state={state} policy={null} canPublish />;
}

function openRules() {
  const autosave = new WidgetAutosave(widget({ status: "active" }), vi.fn());
  renderInApp(<Rules autosave={autosave} />);
  const retention = screen.getByRole<HTMLInputElement>("spinbutton", {
    name: /Lagringstid i dagar/
  });
  const write = (value: string) => {
    fireEvent.focus(retention);
    fireEvent.input(retention, { target: { value } });
  };
  const type = (value: string) => {
    write(value);
    fireEvent.blur(retention);
  };
  const confirm = () => screen.queryByRole("button", { name: "Spara kortare tid" });
  return { autosave, retention, write, type, confirm };
}

it("a shorter retention can be confirmed only while the field shows it", () => {
  const { autosave, retention, type, confirm } = openRules();

  type("14");
  expect(confirm()).not.toBeNull();

  type("14,5");
  expect(retention.value).toBe("14,5");
  expect(confirm()).toBeNull();
  expect(autosave.stranded).toBe(true);

  type("14");
  expect(confirm()).not.toBeNull();

  // Emptied, the field takes back the value that waits.
  type("");
  expect(retention.value).toBe("14");
  expect(confirm()).not.toBeNull();
});

// Leaving the field for "Cancel" would save the longer period that was typed.
it("the question goes while another period is typed", () => {
  const { autosave, retention, write, type, confirm } = openRules();
  type("14");
  write("45");
  expect(confirm()).toBeNull();
  expect(autosave.unsaved).toBe(true);
  expect(autosave.widget.privacy.retention_days).toBe(30);

  write("14");
  expect(confirm()).not.toBeNull();

  write("1");
  expect(confirm()).toBeNull();
  fireEvent.keyDown(retention, { key: "Enter" });
  expect(confirm()).not.toBeNull();
  fireEvent.blur(retention);
  fireEvent.click(screen.getByRole("button", { name: "Avbryt" }));
  expect(retention.value).toBe("30");
});
