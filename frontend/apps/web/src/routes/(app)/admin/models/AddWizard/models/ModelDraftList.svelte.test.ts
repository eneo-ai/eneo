import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import ModelDraftList from "./ModelDraftList.svelte";
import "../../../../../../app.css";

const validateModel = vi.hoisted(() => vi.fn());
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({ modelProviders: { validateModel } })
}));

it("keeps a delayed permission error on the tested model when an earlier row is removed", async () => {
  let finish!: () => void;
  validateModel.mockImplementationOnce(async () => {
    await new Promise<void>((resolve) => {
      finish = resolve;
    });
    return { success: false, code: "provider_permission_denied", error: "upstream failure" };
  });
  const models = ["first", "tested", "third"].map((name) => ({ name, displayName: name }));
  render(ModelDraftList, { models, providerId: "provider", modelType: "completion" });
  await page.getByRole("button", { name: m.test_model() }).nth(1).click();
  await page.getByRole("button", { name: m.remove() }).first().click();
  finish();
  const remaining = page.getByRole("listitem");
  await expect.element(remaining.first()).toHaveTextContent(m.provider_failure_permission_denied());
  await expect.element(remaining.first()).toHaveTextContent("tested");
  await expect
    .element(remaining.nth(1))
    .not.toHaveTextContent(m.provider_failure_permission_denied());
  await expect.element(page.getByText("upstream failure")).not.toBeInTheDocument();
});
