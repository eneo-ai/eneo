import { page, userEvent } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import "../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

vi.mock("$app/navigation", () => ({ goto: vi.fn() }));

import AccessJustificationForm from "./AccessJustificationForm.svelte";

it("has nothing a screen reader would get wrong", async () => {
  const { container } = render(AccessJustificationForm, { onSubmit: vi.fn() });

  await expect
    .element(page.getByRole("button", { name: m.audit_access_reason_label() }))
    .toBeVisible();
  await expectNoAxeViolations(container);
});

it("sends one reason, also when the shortcut is pressed twice", async () => {
  const onSubmit = vi.fn(() => new Promise<void>(() => {}));
  render(AccessJustificationForm, { onSubmit });
  await page.getByLabelText(m.audit_access_reason_label()).click();
  await page.getByRole("option", { name: m.audit_reason_compliance_review() }).click();
  await userEvent.fill(
    page.getByRole("textbox", { name: m.audit_access_description_label() }),
    "Kontrollerar en faktura"
  );

  await userEvent.keyboard("{Control>}{Enter}{Enter}{/Control}");

  expect(onSubmit).toHaveBeenCalledOnce();
});

it("leaves focus alone on a first visit", async () => {
  render(AccessJustificationForm, { onSubmit: vi.fn() });
  await expect
    .element(page.getByRole("heading", { name: m.audit_access_required_title() }))
    .toBeVisible();
  expect(document.activeElement).toBe(document.body);
});
