// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { PageSaveBar } from "./page-save-bar";

afterEach(cleanup);

function show(inPlace: boolean, onSubmit = vi.fn()) {
  render(
    <main id="main-content">
      <form id="skill" onSubmit={onSubmit}>
        <PageSaveBar label="Osparade ändringar" inPlace={inPlace}>
          <button type="submit" form="skill">
            Spara
          </button>
        </PageSaveBar>
      </form>
    </main>
  );
  return {
    onSubmit,
    panel: document.getElementById("main-content")!,
    form: document.getElementById("skill")!,
    bar: screen.getByRole("region", { name: "Osparade ändringar" })
  };
}

it("spans the page panel as its last child, and its Save still submits the form it left", () => {
  const { onSubmit, panel, form, bar } = show(false);
  expect(panel.lastElementChild).toBe(bar);
  expect(form.contains(bar)).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "Spara" }));

  expect(onSubmit).toHaveBeenCalledTimes(1);
});

it("stays where it is rendered when asked to, as in a dialog", () => {
  const { form, bar } = show(true);
  expect(bar.parentElement).toBe(form);
});
