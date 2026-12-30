import { marked } from "marked";
import { describe, expect, it, vi } from "vitest";
import { EneoError } from "@eneo/eneo-js";
import { m } from "$lib/paraglide/messages";
import { ChatService, type ChatPartner } from "./ChatService.svelte";

// Runs in the browser project on purpose: the frame-aligned answer buffer only
// exists where requestAnimationFrame does, and that is where the ordering
// between buffered text and a withheld "<inref" prefix matters.
function chatService(
  ask: ReturnType<typeof vi.fn>,
  options: { inlineStreamErrors?: boolean } = {},
  list = listing()
) {
  return new ChatService({
    ...options,
    eneo: {
      conversations: {
        preflight: vi.fn(),
        ask,
        get: vi.fn(),
        getTurnDiagnostics: vi.fn(),
        list
      }
    } as never,
    chatPartner: partner("assistant-1"),
    initialConversation: null,
    initialHistory: { items: [], count: 0, total_count: 0 }
  });
}

function listing(...ids: string[]) {
  const items = ids.map((id) => ({ id }));
  const page = { items, count: ids.length, total_count: ids.length, next_cursor: null };
  return vi.fn().mockResolvedValue(page);
}

function partner(id: string) {
  return {
    id,
    type: "assistant",
    name: "Assistant",
    completion_model: { id: "model-1", name: "gpt-4o", token_limit: 128000 },
    effective_config: null,
    tools: { assistants: [] },
    attachments: []
  } as unknown as ChatPartner;
}

describe("ChatService stream finalization", () => {
  it("keeps arrival order when the stream ends with a withheld citation prefix", async () => {
    const ask = vi.fn().mockImplementation(async ({ callbacks }) => {
      await callbacks.onOpen();
      callbacks.onFirstChunk({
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
  const brokenOff = (text = "Biblioteket har öppet ") =>
    vi.fn().mockImplementation(async ({ callbacks }) => {
      await callbacks.onOpen();
      callbacks.onFirstChunk({
        id: "message-1",
        session_id: "session-1",
        answer: "",
        references: []
      });
      callbacks.onText({ session_id: "session-1", answer: text, references: [] });
      await new Promise((resolve) => setTimeout(resolve, 100));
      throw new EneoError("The AI response stream ended unexpectedly.", "SERVER", 200, 0);
    });

  it("keeps the text that arrived in the signed-in chat, with the failure below it", async () => {
    const chat = chatService(brokenOff());

    await chat.askQuestion("När har biblioteket öppet?");

    const answer = chat.currentConversation.messages.at(-1)?.answer ?? "";
    expect(answer.startsWith(`Biblioteket har öppet \n\n${m.chat_answer_failed()}`)).toBe(true);
  });

  it.each([
    ["in a code block", "Så här:\n\n```python\nprint(1"],
    ["in a code block with another mark", "~~~\n```\nprint(1"],
    ["in an example that holds a code block", "````markdown\n```\nprint(1)\n```\n"],
    ["in the mark that ends a code block", "```\nprint(1)\n``"],
    ["after a code block", "```\nprint(1)\n```\nKör det "],
    ["after code within the text", "```print(1)``` skriver "]
  ])("says that it failed in plain text when it breaks off %s", async (_where, text) => {
    const chat = chatService(brokenOff(text));

    await chat.askQuestion("Hur skriver jag ut ett tal?");

    const answer = chat.currentConversation.messages.at(-1)?.answer ?? "";
    expect(answer.startsWith(text)).toBe(true);
    expect(marked.lexer(answer).filter(({ type }) => type === "paragraph")).toContainEqual(
      expect.objectContaining({ text: m.chat_answer_failed() })
    );
  });

  it("keeps the partial answer and hands the failure to a caller that reports it itself", async () => {
    const chat = chatService(brokenOff(), { inlineStreamErrors: false });

    await expect(chat.askQuestion("När har biblioteket öppet?")).rejects.toBeInstanceOf(EneoError);

    expect(chat.currentConversation.messages).toHaveLength(1);
    expect(chat.currentConversation.messages.at(-1)?.answer).toBe("Biblioteket har öppet ");
  });
});

describe("ChatService answers left behind", () => {
  const stillWriting = () =>
    vi.fn().mockImplementation(async ({ callbacks, abortController }) => {
      await callbacks.onOpen();
      callbacks.onFirstChunk({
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

  it("ends an answer that is still writing a tool call when another conversation opens", async () => {
    const chat = chatService(stillWriting());
    const abortController = new AbortController();

    const answer = chat.askQuestion("Skriv ett dokument", [], undefined, false, abortController);
    await vi.waitFor(() => expect(chat.currentConversation.id).toBe("session-1"));
    chat.newConversation();
    await answer;

    expect(abortController.signal.aborted).toBe(true);
    expect(chat.askQuestion.isLoading).toBe(false);
    expect(chat.currentConversation.messages).toHaveLength(0);
  });

  it("lists the conversation that was left, which is saved", async () => {
    const chat = chatService(stillWriting(), {}, listing("session-1"));

    const answer = chat.askQuestion("Hej", [], undefined, false, new AbortController());
    await vi.waitFor(() => expect(chat.currentConversation.id).toBe("session-1"));
    chat.newConversation();
    await answer;

    await vi.waitFor(() =>
      expect(chat.loadedConversations.map(({ id }) => id)).toEqual(["session-1"])
    );
  });

  it.each(["answered", "lost"])(
    "shows each conversation once when more are asked for before the list is %s",
    async (outcome) => {
      const page = (next: string | null, ...sessions: string[]) => ({
        items: sessions.map((id) => ({ id })),
        count: sessions.length,
        total_count: 3,
        next_cursor: next
      });
      let settle = () => {};
      const first = page("after-2", "session-1", "session-2");
      const all = page(null, "session-1", "session-2", "session-3");
      const list = vi
        .fn()
        .mockImplementation(async ({ pagination: { cursor, limit } }) =>
          cursor ? page(null, "session-3") : limit > 100 ? all : first
        )
        .mockReturnValueOnce(
          new Promise((resolve, reject) => {
            settle = () => (outcome === "lost" ? reject(new Error("offline")) : resolve(first));
          })
        );
      const chat = chatService(stillWriting(), {}, list);
      chat.init({
        eneo: {} as never,
        chatPartner: partner("assistant-1"),
        initialHistory: page("after-2", "session-2") as never
      });

      const answer = chat.askQuestion("Hej", [], undefined, false, new AbortController());
      await vi.waitFor(() => expect(chat.currentConversation.id).toBe("session-1"));
      chat.newConversation();
      await answer;
      const more = chat.loadMoreConversations();
      settle();
      await more;

      expect(chat.loadedConversations.map(({ id }) => id)).toEqual([
        "session-1",
        "session-2",
        "session-3"
      ]);
    }
  );

  it("loads more for the assistant that was opened, whatever the left one's list does", async () => {
    const next = {
      items: [{ id: "session-2" }, { id: "session-3" }],
      count: 2,
      total_count: 2,
      next_cursor: null
    };
    const list = vi
      .fn()
      .mockReturnValueOnce(new Promise(() => {}))
      .mockResolvedValue(next);
    const chat = chatService(stillWriting(), {}, list);

    const answer = chat.askQuestion("Hej", [], undefined, false, new AbortController());
    await vi.waitFor(() => expect(chat.currentConversation.id).toBe("session-1"));
    chat.newConversation();
    await answer;
    chat.init({
      eneo: {} as never,
      chatPartner: partner("assistant-2"),
      initialHistory: {
        items: [{ id: "session-2" }],
        count: 1,
        total_count: 2,
        next_cursor: "after-2"
      } as never
    });

    void chat.loadMoreConversations();
    await vi.waitFor(() =>
      expect(chat.loadedConversations.map(({ id }) => id)).toEqual(["session-2", "session-3"])
    );
  });

  it("leaves the list to the assistant that was opened instead", async () => {
    const list = listing();
    const chat = chatService(stillWriting(), {}, list);

    const answer = chat.askQuestion("Hej", [], undefined, false, new AbortController());
    await vi.waitFor(() => expect(chat.currentConversation.id).toBe("session-1"));
    chat.changeChatPartner(partner("assistant-2"));
    await answer;

    // A second request could be answered after the user has moved on again.
    expect(list.mock.calls.map(([asked]) => asked.chatPartner.id)).toEqual(["assistant-2"]);
  });

  it.each([
    ["switched to", (chat: ChatService) => chat.changeChatPartner(partner("assistant-2"))],
    [
      "opened with its page",
      (chat: ChatService) =>
        chat.init({
          eneo: {} as never,
          chatPartner: partner("assistant-2"),
          initialHistory: { items: [{ id: "session-2" }], count: 1, total_count: 1 } as never
        })
    ]
  ])("keeps the list of an assistant %s before the left one's is answered", async (_, open) => {
    const list = listing("session-2");
    let answerLate = () => {};
    const late = { items: [{ id: "session-1" }], count: 1, total_count: 9, next_cursor: "more" };
    list.mockReturnValueOnce(new Promise((resolve) => (answerLate = () => resolve(late))));
    const chat = chatService(stillWriting(), {}, list);

    const answer = chat.askQuestion("Hej", [], undefined, false, new AbortController());
    await vi.waitFor(() => expect(chat.currentConversation.id).toBe("session-1"));
    chat.newConversation();
    await answer;
    expect(list).toHaveBeenCalledOnce();

    open(chat);
    const shown = () => chat.loadedConversations.map(({ id }) => id);
    await vi.waitFor(() => expect(shown()).toEqual(["session-2"]));
    answerLate();
    await new Promise((resolve) => setTimeout(resolve));
    expect(shown()).toEqual(["session-2"]);
    expect(chat.hasMoreConversations).toBe(false);
  });
});
