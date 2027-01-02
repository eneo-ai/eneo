import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import "../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";
import LoadError from "./LoadError.svelte";

it("keeps the keyboard's place while it loads again, and hands it on when it is gone", async () => {
  // Not answered, as when only some of what is missing has come.
  const onretry = vi.fn(() => new Promise<void>(() => {}));
  const { container, rerender, unmount } = render(LoadError, { message: "No answer", onretry });
  container.tabIndex = -1;
  const retry = page.getByRole("button", { name: m.retry(), exact: true });

  (retry.element() as HTMLElement).focus();
  await userEvent.keyboard("{Enter}");
  await rerender({ loading: true });
  await userEvent.keyboard("{Enter}");

  expect(onretry).toHaveBeenCalledOnce();
  await expect.element(retry).toHaveAttribute("aria-busy", "true");
  await expect.element(retry).toHaveFocus();
  await expectNoAxeViolations(container);

  unmount();
  await expect.element(container).toHaveFocus();
});

it("does not move the focus of someone who has not been there", async () => {
  const { container, unmount } = render(LoadError, { message: "No answer", onretry: () => {} });
  container.tabIndex = -1;
  await expect.element(page.getByRole("alert")).toBeVisible();

  unmount();
  await new Promise((resolve) => setTimeout(resolve, 20));

  expect(document.activeElement).toBe(document.body);
});

it("leaves the focus where the person has moved it meanwhile", async () => {
  const elsewhere = document.body.appendChild(document.createElement("button"));
  const { container, unmount } = render(LoadError, { message: "No answer", onretry: () => {} });
  container.tabIndex = -1;

  await page.getByRole("button", { name: m.retry(), exact: true }).click();
  elsewhere.focus();
  unmount();
  await new Promise((resolve) => setTimeout(resolve, 20));

  await expect.element(elsewhere).toHaveFocus();
  elsewhere.remove();
});
