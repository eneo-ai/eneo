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

const legacyRequest: EneoUIMessage = {
  id: "first",
  role: "user",
  parts: [{ type: "text", text: "[flow-sketch] Skissa först." }]
};

function Answer({
  parts,
  previous = legacyRequest,
  streaming = false
}: {
  parts: EneoUIMessage["parts"];
  streaming?: boolean;
  previous?: EneoUIMessage;
}) {
  const { references, composer, sketchCardFor } = useFlowChatReferences(flow);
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

describe("file references in a run approval", () => {
  function Details({ version, internal = true }: { version: number; internal?: boolean }) {
    const { references } = useFlowChatReferences(makeFlow({ published_version: 2 }));
    return references.approvalDetails?.(
      {
        is_internal: internal,
        server_name: "flows",
        tool_name: "run_flow",
        arguments: {
          expected_flow_version: version,
          step_inputs: { "step-1": { file_ids: ["new", "unknown", "old"] } }
        }
      },
      [
        { id: "old", name: "Underlag.pdf" },
        { id: "new", name: "Ansökan.pdf" }
      ]
    );
  }

  it("uses the current published step and keeps file order and unresolved ids", () => {
    renderInApp(<Details version={2} />);
    expect(screen.getByText(/Steg 1.*Sammanfatta/)).toBeTruthy();
    expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Ansökan.pdf",
      "unknown",
      "Underlag.pdf"
    ]);
  });

  it("never relabels another version or an external server's inputs", () => {
    renderInApp(
      <>
        <Details version={1} />
        <Details version={2} internal={false} />
      </>
    );
    expect(screen.queryByText(/Sammanfatta|Ansökan.pdf/)).toBeNull();
  });
});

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

  it("only treats a text block as a sketch in the answer to an explicit legacy request", () => {
    const { rerender, container } = renderInApp(<Answer parts={[sketch]} />);
    expect(openSketch()).toBeTruthy();
    const followUp: EneoUIMessage = {
      id: "follow",
      role: "user",
      parts: [{ type: "text", text: "Citera exemplet." }]
    };
    rerender(<Answer parts={[sketch]} previous={followUp} />);
    expect(openSketch()).toBeNull();
    expect(container.textContent).toContain("Läs ansökan");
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
    renderInApp(<Answer parts={[failure, sketch]} />);
    expect(openSketch()).toBeTruthy();
  });

  it("shows human review from a completed internal tool even without a text answer", () => {
    const card = (internal: boolean, text = false) => (
      <Answer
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
          ...(text ? [{ ...sketch, text: "Förklaring.\n\n" + block }] : [])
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
    expect(screen.getByText("Förklaring.").compareDocumentPosition(openSketch()!)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING
    );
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
