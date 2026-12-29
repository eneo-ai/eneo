import type { Assistant } from "@eneo/eneo-js";
import { CalendarDate } from "@internationalized/date";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, expect, it, vi } from "vitest";
import "../../../../../../app.css";
import { m } from "$lib/paraglide/messages";

vi.mock("$app/navigation", () => ({ goto: vi.fn() }));
vi.mock("$app/stores", async () => {
  const { readable } = await import("svelte/store");
  return { page: readable({ url: new URL("https://eneo.test/") }) };
});
const ask = vi.hoisted(() => vi.fn());
vi.mock("$lib/core/Eneo", () => ({ getEneo: () => ({ analytics: { ask } }) }));

import ChatView from "./ChatView.svelte";

type Request = { question: string; onAnswer: (part: string) => void };

const from = (day: number) => ({
  timeframe: { start: new CalendarDate(2026, 11, day), end: new CalendarDate(2026, 12, 23) }
});
const open = () =>
  render(ChatView, {
    assistant: { id: "a1", name: "Klarspråk" } as Assistant,
    includeFollowups: true,
    ...from(24)
  });
const question = page.getByRole("textbox");
const answer = page.getByText("Mest om", { exact: false });

async function send(text: string) {
  await question.fill(text);
  await page.getByRole("button", { name: m.submit_your_question() }).click();
}

/** The next answer comes a part at a time, when the test lets it. */
function holdBack() {
  let part!: (text: string) => void;
  let end!: (answer: { answer: string }) => void;
  ask.mockImplementationOnce(({ onAnswer }: Request) => {
    part = onAnswer;
    return new Promise((resolve) => (end = resolve));
  });
  return { part: (text: string) => part(text), end: (text: string) => end({ answer: text }) };
}

beforeEach(() => void ask.mockReset().mockResolvedValue({ answer: "Mest om bygglov." }));

it.each([
  ["the period", from(25)],
  ["whether follow-up questions count", { includeFollowups: false }]
])("takes an answer away with %s, and leaves its question to be asked again", async (_, chosen) => {
  const { rerender } = await open();
  await send("Vad handlar frågorna om?");
  await expect.element(answer).toBeVisible();
  await expect.element(question).toHaveValue("");

  // The same choice again, as another object.
  await rerender(from(24));
  await expect.element(answer).toBeVisible();

  await rerender(chosen);
  await expect.element(answer).not.toBeInTheDocument();
  await expect.element(question).toHaveValue("Vad handlar frågorna om?");
});

it("leaves out the rest of an answer about the period before", async () => {
  const late = holdBack();
  const { rerender } = await open();
  await send("Vad handlar frågorna om?");
  late.part("Mest om ");
  await expect.element(answer).toBeVisible();

  await rerender(from(25));
  await expect.element(answer).not.toBeInTheDocument();
  ask.mockResolvedValueOnce({ answer: "Mest om hyra." });
  await send("Vilka avtal gäller det?");
  await expect.element(page.getByText("Mest om hyra.")).toBeVisible();

  late.part("bygglov.");
  late.end("Mest om bygglov.");
  await new Promise((resolve) => setTimeout(resolve, 100));
  await expect.element(page.getByText("Mest om hyra.")).toBeVisible();
  await expect.element(page.getByText("bygglov", { exact: false })).not.toBeInTheDocument();
});

it("leaves out the rest of an answer that has been cleared", async () => {
  const late = holdBack();
  await open();
  await send("Vad handlar frågorna om?");
  late.part("Mest om ");
  await page.getByRole("button", { name: m.new_questions() }).click();

  late.part("bygglov.");
  late.end("Mest om bygglov.");
  await new Promise((resolve) => setTimeout(resolve, 100));
  await expect.element(answer).not.toBeInTheDocument();
  await question.fill("Vilka avtal gäller det?");
  await expect.element(page.getByRole("button", { name: m.submit_your_question() })).toBeEnabled();
});
