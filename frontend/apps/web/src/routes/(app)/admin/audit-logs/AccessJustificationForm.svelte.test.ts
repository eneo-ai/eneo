import { page } from "@vitest/browser/context";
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
