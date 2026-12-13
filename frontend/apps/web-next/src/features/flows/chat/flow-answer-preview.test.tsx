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

function Answer({
  parts,
  streaming = false
}: {
  parts: EneoUIMessage["parts"];
  streaming?: boolean;
}) {
  const { references, composer } = useFlowChatReferences(flow);
  return (
    <FlowReferences flow={flow} composer={composer} onShowStep={() => true}>
      <ChatMessage
        assistant={assistant}
        message={{ id: "answer", role: "assistant", parts }}
        references={references}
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
