// Each question is a button, yet its text can be marked without opening the details.
import { CalendarDate } from "@internationalized/date";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import "../../../../../../app.css";
import type { getEneo } from "$lib/core/Eneo";
import QuestionTable from "./QuestionTable.svelte";

vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({ logging: { get: async () => ({}) } })
}));

const questions = [
  {
    id: "1",
    question: "Hur ansöker jag om bygglov?",
    created_at: "2026-12-01T09:00:00Z",
    session_id: "a"
  }
];

it("keeps marked text without opening, and still opens on a click and on Enter", async () => {
  await page.viewport(900, 600);
  render(QuestionTable, {
    assistantId: "assistant",
    eneo: {
      analytics: { listQuestionsPaginated: async () => ({ items: questions, total_count: 1 }) }
    } as unknown as ReturnType<typeof getEneo>,
    includeFollowups: true,
    timeframe: { start: new CalendarDate(2026, 12, 1), end: new CalendarDate(2026, 12, 2) },
    active: true
  });
  const question = page.getByRole("button", { name: "Hur ansöker jag om bygglov?" });
  const dialog = page.getByRole("dialog");

  // From the edge of the button, where marking a whole question starts
  await userEvent.dragAndDrop(question, question, {
    sourcePosition: { x: 4, y: 14 },
    targetPosition: { x: 120, y: 14 }
  });
  expect(getSelection()?.toString()).toContain("Hur ansöker");
  await expect.element(dialog).not.toBeInTheDocument();

  await question.click();
  await expect.element(dialog).toBeVisible();

  await userEvent.keyboard("{Escape}");
  await expect.element(dialog).not.toBeInTheDocument();

  (question.element() as HTMLElement).focus();
  await userEvent.keyboard("{Enter}");
  await expect.element(dialog).toBeVisible();
});
