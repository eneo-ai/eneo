import { page, userEvent } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { expect, it } from "vitest";
import { m } from "$lib/paraglide/messages";
import { getModelKwargOptionLabel } from "$lib/features/ai-models/ModelKwargCapabilities";
import { expectNoAxeViolations } from "$lib/test/axe";
import ReasoningLevelsChoice from "./ReasoningLevelsChoice.svelte";
import { createEmptyDraft, type ModelDraftState } from "./draft";
import "../../../../../../app.css";

function reasoningDraft(overrides: Partial<ModelDraftState> = {}): ModelDraftState {
  const draft = $state({
    ...createEmptyDraft("completion", "hosted_vllm"),
    reasoning: true,
    ...overrides
  });
  return draft;
}

const own = () => page.getByRole("checkbox", { name: m.model_reasoning_levels_own() });
const level = (name: string) =>
  page.getByRole("checkbox", { name: new RegExp(`^${getModelKwargOptionLabel(name)}`) });

it("shows what Eneo offers, and the levels to tick once they are taken over", async () => {
  const draft = reasoningDraft({
    reasoningLevels: ["low", "medium", "high"],
    knownReasoningLevels: ["low", "medium", "high"]
  });
  render(ReasoningLevelsChoice, { draft });

  await expect.element(own()).not.toBeChecked();
  await expect
    .element(
      page.getByText(
        m.model_reasoning_levels_auto_now({
          levels: ["low", "medium", "high"].map(getModelKwargOptionLabel).join(", ")
        })
      )
    )
    .toBeVisible();
  await expect
    .element(page.getByRole("group", { name: m.model_reasoning_levels_label() }))
    .not.toBeInTheDocument();

  await own().click();

  await expect
    .element(page.getByRole("group", { name: m.model_reasoning_levels_label() }))
    .toBeVisible();
  await expect.element(level("low")).toBeChecked();
  await expect.element(level("none")).not.toBeChecked();
  await expect.element(level("xhigh")).not.toBeChecked();
  await expectNoAxeViolations(document.body);

  await level("xhigh").click();
  await level("none").click();
  await level("medium").click();

  expect(draft.ownReasoningLevels).toBe(true);
  expect(draft.reasoningLevels).toEqual(["none", "low", "high", "xhigh"]);
});

it("says what no ticked level means", async () => {
  const draft = reasoningDraft({
    ownReasoningLevels: true,
    reasoningLevels: ["none"],
    storedReasoningLevels: { levels: ["none"], isOwn: true }
  });
  render(ReasoningLevelsChoice, { draft });

  await expect.element(page.getByText(m.model_reasoning_levels_hint())).toBeVisible();
  await level("none").click();

  await expect.element(page.getByText(m.model_reasoning_levels_none())).toBeVisible();
  expect(draft.reasoningLevels).toEqual([]);
});

it("starts with no level ticked for a model Eneo knows none of, worked with the keyboard", async () => {
  const draft = reasoningDraft();
  render(ReasoningLevelsChoice, { draft });

  await expect.element(page.getByText(m.model_reasoning_levels_auto())).toBeVisible();

  (own().element() as HTMLElement).focus();
  await userEvent.keyboard(" ");
  await expect.element(own()).toBeChecked();
  await expect.element(page.getByText(m.model_reasoning_levels_none())).toBeVisible();
  for (const name of ["none", "minimal", "low", "medium", "high", "xhigh", "max"]) {
    await expect.element(level(name)).not.toBeChecked();
  }

  (level("max").element() as HTMLElement).focus();
  await userEvent.keyboard(" ");
  (level("low").element() as HTMLElement).focus();
  await userEvent.keyboard(" ");

  await expect.element(level("max")).toBeChecked();
  expect(draft.reasoningLevels).toEqual(["low", "max"]);
});
