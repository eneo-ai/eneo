import { page, userEvent } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import "../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

vi.mock("$app/navigation", () => ({ goto: vi.fn() }));

import { goto } from "$app/navigation";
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

it("leaves the audit log for the admin page when it is cancelled", async () => {
  render(AccessJustificationForm, { onSubmit: vi.fn() });
  await page.getByRole("button", { name: m.audit_access_cancel() }).click();
  expect(goto).toHaveBeenCalledExactlyOnceWith("/admin");
});

it("keeps both buttons within reach on a phone", async () => {
  const before = { width: window.innerWidth, height: window.innerHeight };
  await page.viewport(390, 844);
  try {
    const { container } = render(AccessJustificationForm, { onSubmit: vi.fn() });
    const submit = page.getByRole("button", { name: m.audit_access_submit() });
    await expect.element(submit).toBeVisible();

    const form = container.querySelector("form")!.getBoundingClientRect();
    for (const button of [submit, page.getByRole("button", { name: m.audit_access_cancel() })]) {
      const { left, right } = button.element().getBoundingClientRect();
      expect(left).toBeGreaterThanOrEqual(form.left - 1);
      expect(right).toBeLessThanOrEqual(form.right + 1);
    }
  } finally {
    await page.viewport(before.width, before.height);
  }
});
