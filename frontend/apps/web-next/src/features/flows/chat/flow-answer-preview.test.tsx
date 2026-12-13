// @vitest-environment jsdom
import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ChatMessage } from "@/features/chat/chat-message";
import type { EneoUIMessage } from "@/lib/chat/types";
import { renderInApp } from "@/test/render";
import { makeFlow } from "../flow-fixtures";
import { FlowReferences } from "./reference-pill";
import { useFlowChatReferences } from "./use-flow-chat-references";

afterEach(cleanup);

const flow = makeFlow();
const assistant = { id: "assistant", name: "Flödesassistenten" };
const block = "```flow\n1. Läs ansökan <- 0\n```";
const sketch = { type: "text", text: block, state: "done" } as const;

const legacyHistory: EneoUIMessage[] = [
  { id: "first", role: "user", parts: [{ type: "text", text: "[flow-sketch] Skissa först." }] },
  { id: "answer", role: "assistant", parts: [sketch] }
];

function Answer({
  parts,
  history = legacyHistory,
  previous,
  streaming = false
}: {
  parts: EneoUIMessage["parts"];
  streaming?: boolean;
  history?: EneoUIMessage[];
  previous?: EneoUIMessage;
}) {
  const { references, composer, sketchCardFor } = useFlowChatReferences(flow, history);
  return (
    <FlowReferences flow={flow} composer={composer} onShowStep={() => true}>
      <ChatMessage
        assistant={assistant}
        message={{ id: "answer", role: "assistant", parts }}
        references={references}
        previousMessage={previous}
        toolCards={sketchCardFor}
        isStreaming={streaming}
      />
    </FlowReferences>
  );
}

const openSketch = () => screen.queryByRole("button", { name: "Visa skissen" });

describe("the flow chat's answer preview", () => {
  it("replaces only the final block when streaming finishes, keeping the explanation and step link", () => {
    const parts = [{ ...sketch, text: "## Plan\n\nSe @[Sammanfatta](step:step-1).\n\n" + block }];
    const { container, rerender } = renderInApp(<Answer parts={parts} streaming />);
    expect(openSketch()).toBeNull();

    rerender(<Answer parts={parts} />);
    expect(openSketch()).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Plan" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Steg 1: Sammanfatta" })).toBeTruthy();
    expect(container.textContent).not.toContain("<- 0");
  });

  it.each<[string, EneoUIMessage["parts"]]>([
    ["an interrupted text part", [{ ...sketch, state: "streaming" }]],
    ["an unclosed block", [{ ...sketch, text: block.slice(0, -3) }]],
    ["a failed answer", [sketch, { type: "data-error", data: { code: 9003 } }]],
    ["a later text part", [sketch, { type: "text", text: "Rättelse." }]]
  ])("keeps the original instructions readable for %s", (_, parts) => {
    const { container } = renderInApp(<Answer parts={parts} />);
    expect(openSketch()).toBeNull();
    expect(container.textContent).toContain("Läs ansökan");
  });

  it("does not turn a copied block in an ordinary answer into a proposal", () => {
    renderInApp(<Answer parts={[sketch]} history={[]} />);
    expect(openSketch()).toBeNull();
  });

  it("keeps a revised sketch in the history after an unmarked follow-up", () => {
    const history: EneoUIMessage[] = [
      legacyHistory[0]!,
      { ...legacyHistory[1]!, id: "original" },
      { id: "follow", role: "user", parts: [{ type: "text", text: "Lägg till granskning." }] },
      legacyHistory[1]!
    ];
    renderInApp(<Answer parts={[sketch]} history={history} />);
    expect(openSketch()).toBeTruthy();
  });

  it("does not interpret a new answer as text-based history when reopening an old chat", () => {
    const history = legacyHistory.map((message) => ({ ...message, id: "old-" + message.id }));
    renderInApp(<Answer parts={[sketch]} history={history} />);
    expect(openSketch()).toBeNull();
  });

  it("can finish a restored sketch draft before the next reload", () => {
    renderInApp(<Answer parts={[sketch]} history={[]} previous={legacyHistory[0]} />);
    expect(openSketch()).toBeTruthy();
  });

  it("preserves a restored draft's text sketch after an unsuccessful tool call", () => {
    const failure = {
      type: "dynamic-tool",
      toolName: "sketch_flow",
      toolCallId: "rejected",
      input: {},
      state: "output-error",
      errorText: "Invalid sources"
    } as const;
    renderInApp(<Answer parts={[failure, sketch]} history={[]} previous={legacyHistory[0]} />);
    expect(openSketch()).toBeTruthy();
  });

  it("shows human review from a completed internal tool even without a text answer", () => {
    const card = (internal: boolean, text = false) => (
      <Answer
        history={[]}
        previous={text ? legacyHistory[0] : undefined}
        parts={[
          {
            type: "dynamic-tool",
            toolName: "sketch_flow",
            toolCallId: "sketch",
            input: {},
            state: "output-available",
            output: { status: "succeeded" },
            resultProviderMetadata: {
              eneo: {
                server_name: "flows",
                is_internal: internal,
                result_status: "succeeded",
                structured_content: {
                  steps: [
                    { name: "Läs ansökan", purpose: "Läs PDF:en.", review: true, sources: [0] }
                  ]
                }
              }
            }
          },
          ...(text ? [sketch] : [])
        ]}
      />
    );
    const view = renderInApp(card(false));
    expect(openSketch()).toBeNull();
    view.rerender(card(true));
    expect(openSketch()).toBeTruthy();
    expect(screen.getByText("Granskas av en person")).toBeTruthy();
    expect(screen.getByText("Läs PDF:en.")).toBeTruthy();
    view.rerender(card(true, true));
    expect(screen.getAllByRole("button", { name: "Visa skissen" })).toHaveLength(1);
  });

  it("leaves ordinary replies and chats without flow references alone", () => {
    const text = "Läs ansökan och stäm av med handläggaren.";
    const { rerender } = renderInApp(<Answer parts={[{ type: "text", text }]} />);
    expect(screen.getByText(text)).toBeTruthy();
    expect(openSketch()).toBeNull();
    rerender(
      <ChatMessage
        assistant={assistant}
        message={{ id: "other", role: "assistant", parts: [sketch] }}
      />
    );
    expect(openSketch()).toBeNull();
  });
});
