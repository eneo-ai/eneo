import { describe, expect, it, vi } from "vitest";
import { EneoError } from "@eneo/eneo-js";
import { m } from "$lib/paraglide/messages";
import { ChatService, type ChatPartner } from "./ChatService.svelte";

// Runs in the browser project on purpose: the frame-aligned answer buffer only
// exists where requestAnimationFrame does, and that is where the ordering
// between buffered text and a withheld "<inref" prefix matters.
function chatService(
  ask: ReturnType<typeof vi.fn>,
  options: { inlineStreamErrors?: boolean } = {}
) {
  return new ChatService({
    ...options,
    eneo: {
      conversations: {
        preflight: vi.fn(),
        ask,
        get: vi.fn(),
        getTurnDiagnostics: vi.fn(),
        list: vi.fn().mockResolvedValue({ items: [], count: 0, total_count: 0, next_cursor: null })
      }
    } as never,
    chatPartner: {
      id: "assistant-1",
      type: "assistant",
      name: "Assistant",
      completion_model: { id: "model-1", name: "gpt-4o", token_limit: 128000 },
      effective_config: null,
      tools: { assistants: [] },
      attachments: []
    } as unknown as ChatPartner,
    initialConversation: null,
    initialHistory: { items: [], count: 0, total_count: 0 }
  });
}

describe("ChatService stream finalization", () => {
  it("lists sources when the answer cites them", async () => {
    const source = { id: "abcdef12-0000", metadata: { title: "Policy" } };
    const ask = vi.fn().mockImplementation(async ({ callbacks }) => {
      await callbacks.onOpen();
      callbacks.onFirstChunk({
        answer_format: "parts-v1",
        answer_content: { parts: [], sources: [] },
        id: "message-1",
        session_id: "session-1",
        answer: "",
        references: [source]
      });
      expect(chat.currentConversation.messages.at(-1)?.references).toEqual([]);
      callbacks.onText({
        session_id: "session-1",
        answer: 'Yes.<inref id="abcdef12"/>',
        references: [source]
      });
    });
    const chat = chatService(ask);
    await chat.askQuestion("Policy?");
    expect(chat.currentConversation.messages.at(-1)?.references).toEqual([source]);
  });

  it("keeps arrival order when the stream ends with a withheld citation prefix", async () => {
    const ask = vi.fn().mockImplementation(async ({ callbacks }) => {
      await callbacks.onOpen();
      callbacks.onFirstChunk({
        answer_format: "parts-v1",
        answer_content: { parts: [], sources: [] },
        id: "message-1",
        session_id: "session-1",
        answer: "",
        references: []
      });
      // "Hello " waits for the next animation frame; "<inref" is held back as a
      // possible citation. The stream ends before either is flushed.
      callbacks.onText({ session_id: "session-1", answer: "Hello ", references: [] });
      callbacks.onText({ session_id: "session-1", answer: "<inref", references: [] });
    });
    const chat = chatService(ask);

    await chat.askQuestion("Hi");

    expect(chat.currentConversation.messages.at(-1)?.answer).toBe("Hello <inref");
  });

  it("keeps the specialist steps when the turn fails before any synthesis text", async () => {
    const consultation = {
      id: "consultation-1",
      ordinal: 1,
      assistant_id: "specialist-1",
      assistant_name: "HR",
      question: "Vacation days?",
      answer: "25 days.",
      status: "complete",
      tool_calls: []
    };
    const ask = vi.fn().mockImplementation(async ({ callbacks }) => {
      await callbacks.onOpen();
      callbacks.onFirstChunk({
        answer_format: "parts-v1",
        answer_content: { parts: [], sources: [] },
        id: "message-1",
        session_id: "session-1",
        answer: "",
        references: []
      });
      callbacks.onEneoEvent({
        eneo_event_type: "consultation",
        session_id: "session-1",
        consultations: [consultation]
      });
      // The parent's own budget runs out before it streams a single token.
      throw new EneoError("limit", "SERVER", 422, 0, { code: "execution_limit_duration" });
    });
    const chat = chatService(ask);

    await chat.askQuestion("Plan the meeting");

    const message = chat.currentConversation.messages.at(-1);
    expect(chat.currentConversation.messages).toHaveLength(1);
    expect(message?.consultations?.map((item) => item.id)).toEqual(["consultation-1"]);
    expect(message?.answer).not.toBe("");
  });
});

describe("ChatService answers that break off mid-stream", () => {
  // Some text arrives and is rendered, then the stream fails.
  const brokenOff = () =>
    vi.fn().mockImplementation(async ({ callbacks }) => {
      await callbacks.onOpen();
      callbacks.onFirstChunk({
        answer_format: "parts-v1",
        answer_content: { parts: [], sources: [] },
        id: "message-1",
        session_id: "session-1",
        answer: "",
        references: []
      });
      callbacks.onText({
        session_id: "session-1",
        answer: "Biblioteket har öppet ",
        references: []
      });
      await new Promise((resolve) => setTimeout(resolve, 100));
      throw new EneoError("The AI response stream ended unexpectedly.", "SERVER", 200, 0);
    });

  it("writes the failure into the answer in the signed-in chat", async () => {
    const chat = chatService(brokenOff());

    await chat.askQuestion("När har biblioteket öppet?");

    const answer = chat.currentConversation.messages.at(-1)?.answer ?? "";
    expect(answer.startsWith(m.chat_answer_failed())).toBe(true);
  });

  it("keeps the partial answer and hands the failure to a caller that reports it itself", async () => {
    const chat = chatService(brokenOff(), { inlineStreamErrors: false });

    await expect(chat.askQuestion("När har biblioteket öppet?")).rejects.toBeInstanceOf(EneoError);

    expect(chat.currentConversation.messages).toHaveLength(1);
    expect(chat.currentConversation.messages.at(-1)?.answer).toBe("Biblioteket har öppet ");
  });
});

describe("ChatService answers left behind", () => {
  it("ends an answer that is still writing a tool call when another conversation opens", async () => {
    const ask = vi.fn().mockImplementation(async ({ callbacks, abortController }) => {
      await callbacks.onOpen();
      callbacks.onFirstChunk({
        answer_format: "parts-v1",
        answer_content: { parts: [], sources: [] },
        id: "message-1",
        session_id: "session-1",
        answer: "",
        references: []
      });
      // Only tool call arguments arrive from here on: no text event follows.
      await new Promise<void>((_, reject) => {
        abortController.signal.addEventListener("abort", () =>
          reject(new DOMException("Aborted", "AbortError"))
        );
      });
    });
    const chat = chatService(ask);
    const abortController = new AbortController();

    const answer = chat.askQuestion("Skriv ett dokument", [], undefined, false, abortController);
    await vi.waitFor(() => expect(chat.currentConversation.id).toBe("session-1"));
    chat.newConversation();
    await answer;

    expect(abortController.signal.aborted).toBe(true);
    expect(chat.askQuestion.isLoading).toBe(false);
    expect(chat.currentConversation.messages).toHaveLength(0);
  });
});
