// @vitest-environment jsdom
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { QuestionPrompt } from "./question-prompt";
import type { OpenQuestion } from "./questions";

afterEach(cleanup);

const single: OpenQuestion = {
  messageId: "a1",
  toolCallId: "ask-1",
  question: "Vem ska läsa PM:et?",
  header: "Mottagare",
  options: [
    { label: "Nämnden", description: "Beslutsunderlag." },
    { label: "Ledningen", description: "Läget i korthet." }
  ],
  multiSelect: false
};
const several: OpenQuestion = {
  ...single,
  toolCallId: "ask-2",
  question: "Vilka delar?",
  header: null,
  options: [
    { label: "Riktlinjer", description: null },
    { label: "Mallar", description: null }
  ],
  multiSelect: true
};

function render(question: OpenQuestion) {
  const onAnswer = vi.fn();
  const onDismiss = vi.fn();
  renderInApp(<QuestionPrompt question={question} onAnswer={onAnswer} onDismiss={onDismiss} />);
  return { onAnswer, onDismiss };
}

describe("QuestionPrompt", () => {
  it("uses readable reference labels while preserving the original option in the answer", () => {
    const onAnswer = vi.fn();
    const raw = "@[Källa](step:id)";
    renderInApp(
      <QuestionPrompt
        question={{
          ...single,
          question: `Läsa ${raw}?`,
          options: [{ label: raw, description: `Använd ${raw}.` }, single.options[1]!]
        }}
        plainText={(text) => text.replace(raw, "Källa")}
        onAnswer={onAnswer}
        onDismiss={vi.fn()}
      />
    );
    expect(screen.getByRole("heading", { name: "Läsa Källa?" })).toBeTruthy();
    expect(screen.getByText("Använd Källa.")).toBeTruthy();
    expect(screen.queryByText(/step:id/)).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: /Källa/ }));
    fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    expect(onAnswer).toHaveBeenCalledWith(raw, expect.any(Object));
  });

  it("lets the person correct a single choice before sending it", () => {
    const { onAnswer } = render(single);
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.click(screen.getByRole("radio", { name: /Ledningen/ }));
    expect(onAnswer).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    expect(onAnswer).toHaveBeenCalledTimes(1);
    expect(onAnswer).toHaveBeenCalledWith("Ledningen", expect.any(Object));
  });

  it("only uses number keys in the options and never submits a shortcut", () => {
    const { onAnswer } = render(single);
    const first = screen.getByRole("radio", { name: /Nämnden/ });
    const second = screen.getByRole("radio", { name: /Ledningen/ });
    fireEvent.keyDown(window, { key: "2" });
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "2" });
    fireEvent.keyDown(first, { key: "2", ctrlKey: true });
    expect(screen.queryByRole("radio", { checked: true })).toBeNull();
    fireEvent.keyDown(first, { key: "2" });
    expect(screen.getByRole("radio", { checked: true })).toBe(second);
    expect(onAnswer).not.toHaveBeenCalled();
  });

  it("can clear the pick and keep a handwritten answer", () => {
    const { onAnswer } = render(single);
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Egen grupp" } });
    fireEvent.click(screen.getByRole("button", { name: "Rensa val" }));
    fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    expect(onAnswer).toHaveBeenCalledWith("Egen grupp", expect.any(Object));
  });

  it("sends the person's own words from the field on Enter", () => {
    const { onAnswer } = render(single);
    const other = screen.getByRole("textbox", { name: "Eget svar eller tillägg" });
    fireEvent.change(other, { target: { value: "Revisorerna" } });
    fireEvent.keyDown(other, { key: "Enter" });
    expect(onAnswer).toHaveBeenCalledWith("Revisorerna", expect.any(Object));
  });

  it("joins several picks in the question's order and waits for Svara", () => {
    const { onAnswer } = render(several);
    fireEvent.click(screen.getByRole("checkbox", { name: /Mallar/ }));
    expect(onAnswer).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox", { name: /Riktlinjer/ }));
    fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    expect(onAnswer).toHaveBeenCalledWith("Riktlinjer, Mallar", expect.any(Object));
  });

  it("hands over to the composer on Esc in the field or the free-answer action", () => {
    const { onDismiss, onAnswer } = render(single);
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Eget svar eller tillägg" }), {
      key: "Escape"
    });
    fireEvent.click(screen.getByRole("button", { name: "Skriv i chatten" }));
    expect(onDismiss).toHaveBeenCalledTimes(2);
    expect(onAnswer).not.toHaveBeenCalled();
  });

  it("names the question's subject and has no axe violations", async () => {
    render(single);
    expect(screen.getByText("Mottagare")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Vem ska läsa PM:et?" })).toBeTruthy();
    await expectNoAxeViolations(document.body);
  });
});
