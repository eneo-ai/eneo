import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import { getLocale, overwriteGetLocale } from "$lib/paraglide/runtime";
import SpecialistInstructions from "./SpecialistInstructions.svelte";

const resolveLocale = getLocale;
const instructions = {
  consultation: 'Cite the original <inref id="xxxxxxxx"/>.',
  source_reading: "Read a passage with its source_id.",
  specialist: "\n\nGive a concise answer in the user's language."
};

afterEach(() => {
  overwriteGetLocale(resolveLocale);
});

describe("Specialist instructions", () => {
  it.each([
    ["sv", "Så samarbetar assistenten med specialister", "Visa Eneos exakta instruktioner"],
    ["en", "How the assistant works with specialists", "Show Eneo’s exact instructions"]
  ] as const)(
    "explains the behaviour in %s and loads the original wording on demand",
    async (locale, title, action) => {
      overwriteGetLocale(() => locale);
      const loadInstructions = vi.fn(async () => instructions);
      const { container } = render(SpecialistInstructions, { loadInstructions });
      const explanation = page.getByRole("button", { name: title });
      await expect.element(explanation).toHaveAttribute("aria-expanded", "false");
      await userEvent.tab();
      await expect.element(explanation).toHaveFocus();
      await userEvent.keyboard("{Enter}");
      await expect.element(page.getByText(m.specialists_how_it_works_text())).toBeVisible();
      await expect.element(page.getByText(m.specialists_conflicting_sources())).toBeVisible();
      expect(loadInstructions).not.toHaveBeenCalled();

      const exact = page.getByRole("button", { name: action });
      await userEvent.tab();
      await expect.element(exact).toHaveFocus();
      await userEvent.keyboard(" ");
      await expect.element(page.getByText(instructions.consultation)).toBeVisible();
      expect(
        Array.from(container.querySelectorAll('dd[lang="en"]'), (node) => node.textContent)
      ).toEqual([instructions.consultation, instructions.source_reading, instructions.specialist]);
      await expect.element(page.getByRole("link")).not.toBeInTheDocument();
      await exact.click();
      await expect.element(exact).toHaveAttribute("aria-expanded", "false");
      await exact.click();
      await expect.element(page.getByText(instructions.source_reading)).toBeVisible();
      expect(loadInstructions).toHaveBeenCalledTimes(1);
    }
  );

  it("keeps the explanation available and allows retry after a load error", async () => {
    const loadInstructions = vi
      .fn(async () => instructions)
      .mockRejectedValueOnce(new Error("offline"));
    render(SpecialistInstructions, { loadInstructions });
    await page.getByRole("button", { name: m.specialists_how_it_works() }).click();
    await page.getByRole("button", { name: m.specialists_exact_instructions() }).click();
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.specialists_instructions_error());
    await expect.element(page.getByText(m.specialists_how_it_works_text())).toBeVisible();
    await page.getByRole("button", { name: m.retry() }).click();
    await expect.element(page.getByText(instructions.consultation)).toBeVisible();
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
  });
});
