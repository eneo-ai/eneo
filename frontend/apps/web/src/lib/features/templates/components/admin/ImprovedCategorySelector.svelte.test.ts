import { page } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { expect, it } from "vitest";
import "../../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";
import ImprovedCategorySelector from "./ImprovedCategorySelector.svelte";

it("gives each choice the name of its label", async () => {
  const { container } = render(ImprovedCategorySelector, { type: "assistant" });

  // Chrome drops a label's text from the name when the control sits in an element with
  // role="group" inside the label. Playwright does not, so axe is what notices.
  await expect.element(page.getByRole("radio", { name: m.predefined() })).toBeChecked();
  await expectNoAxeViolations(container);
});
