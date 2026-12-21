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

it("a shorter retention can be confirmed only while the field shows it", () => {
  const autosave = new WidgetAutosave(widget({ status: "active" }), vi.fn());
  renderInApp(<Rules autosave={autosave} />);
  const retention = screen.getByRole<HTMLInputElement>("spinbutton", {
    name: /Lagringstid i dagar/
  });
  const type = (value: string) => {
    fireEvent.focus(retention);
    fireEvent.change(retention, { target: { value } });
    fireEvent.blur(retention);
  };
  const confirm = () => screen.queryByRole("button", { name: "Spara kortare tid" });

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
