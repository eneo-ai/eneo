// @vitest-environment jsdom
import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { PageSaveBar } from "./page-save-bar";

afterEach(cleanup);

it("is a named region around the page's Save, in the form it is rendered in", async () => {
  const { container } = renderInApp(
    <main>
      <form aria-label="Policy">
        <PageSaveBar label="Osparade ändringar">
          <p>Du har osparade ändringar.</p>
          <button type="submit">Spara</button>
        </PageSaveBar>
      </form>
    </main>
  );

  const bar = screen.getByRole("region", { name: "Osparade ändringar" });
  expect(within(bar).getByRole("button", { name: "Spara" })).toBeTruthy();
  expect(screen.getByRole("form", { name: "Policy" }).contains(bar)).toBe(true);
  await expectNoAxeViolations(container);
});
