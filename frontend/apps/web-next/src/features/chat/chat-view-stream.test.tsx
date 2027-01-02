// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { onlineManager } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { browserApi } from "@/lib/api/browser";
import { recentConversationsQueryOptions } from "@/lib/api/conversations";
import type { ChatPartner, EneoUIMessage } from "@/lib/chat/types";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp, testAppContext, testQueryClient } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { ChatView, type ActivityState } from "./chat-view";
import type { Schema } from "@/lib/api/models";
import { ModelReasoningPicker } from "./model-reasoning-picker";
import { awaitPartnerUpdates, queuePartnerUpdate } from "./partner-updates";

const spies = vi.hoisted(() => ({
  announce: vi.fn(),
  sent: [] as { text: string; body: unknown }[],
  mode: "fail" as
    | "fail"
    | "refused"
    | "json"
    | "answer"
    | "hold"
    | "approval"
    | "approval-break"
    | "specialist-approval"
    | "provider"
    | "late-context",
  contextStream: null as ReadableStreamDefaultController<Record<string, unknown>> | null,
  titled: [] as string[],
  rated: [] as { path: string; params: unknown; body: unknown }[],
  /** While set, the files upload waits for the test to finish it. */
  holdUpload: null as null | ((upload: { id: string; name: string }) => void),
  /** The answer to a preflight, once a test has one. */
  estimate: null as null | Schema<"PreflightResponse">
}));

// Fails before streaming starts, or streams a short answer (AI SDK UI chunks).
vi.mock("@/lib/chat/transport", () => ({
  createChatTransport: () => ({
    sendMessages: async ({
      messages,
      body,
      abortSignal
    }: {
      messages: EneoUIMessage[];
      body: unknown;
      abortSignal?: AbortSignal;
    }) => {
      const last = messages.at(-1);
      const text = last?.parts.find((part) => part.type === "text");
      spies.sent.push({ text: text?.type === "text" ? text.text : "", body });
      if (spies.mode === "fail") throw new Error("Tjänsten svarar inte");
      if (spies.mode === "refused") {
        const { EneoApiError } = await import("@/lib/api/errors");
        throw new EneoApiError("Not authenticated", { status: 401, traceId: "trace-1" });
      }
      // The SDK hands the backend's error text over as an Error message.
      if (spies.mode === "json") throw new Error('{"message":"Not authenticated"}');
      if (spies.mode === "late-context") {
        return new ReadableStream<Record<string, unknown>>({
          start(controller) {
            spies.contextStream = controller;
            controller.enqueue({
              type: "data-session",
              data: {
                session_id: "s-context",
                files: [],
                web_search_references: []
              }
            });
          }
        });
      }
      if (
        spies.mode === "approval" ||
        spies.mode === "approval-break" ||
        spies.mode === "specialist-approval"
      ) {
        // A tool asks first; the stream waits for the decision, or breaks.
        return new ReadableStream({
          start(controller) {
            controller.enqueue({ type: "start", messageId: "answer-1" });
            const tool = {
              server_name: "diarium",
              tool_name: "sok_arende",
              title: "Sök ärende i diariet",
              tool_call_id: "call-1",
              arguments: { arendenummer: "BN 2026-0412" }
            };
            controller.enqueue(
              spies.mode === "specialist-approval"
                ? {
                    type: "data-consultation",
                    id: "child-1",
                    data: {
                      id: "child-1",
                      ordinal: 1,
                      assistant_id: "specialist",
                      assistant_name: "IT",
                      question: "Find the case",
                      status: "awaiting_approval",
                      approval_id: "ap-1",
                      awaiting_tool_call_ids: ["call-1"],
                      tool_calls: [
                        { ...tool, step_id: "prior", approved: true, result_status: "succeeded" },
                        { ...tool, step_id: "current", approved: null, result_status: "pending" }
                      ]
                    }
                  }
                : {
                    type: "data-tool-approval",
                    id: "ap-1",
                    data: {
                      approval_id: "ap-1",
                      status: "pending",
                      tools: [tool]
                    }
                  }
            );
            if (spies.mode === "approval-break") {
              setTimeout(() => controller.error(new Error("Anslutningen bröts")), 0);
            }
            abortSignal?.addEventListener("abort", () =>
              controller.error(new DOMException("Aborted", "AbortError"))
            );
          }
        });
      }
      if (spies.mode === "provider") {
        const { loadFixtures } = await import("@/lib/chat/contract-fixtures");
        const fixture = loadFixtures().find((item) => item.name === "backend-error")!;
        return new ReadableStream({
          start(controller) {
            for (const chunk of fixture.events) controller.enqueue(chunk);
            controller.close();
          }
        });
      }
      const session = {
        type: "data-session",
        data: {
          session_id: "session-1",
          completion_model: { id: "m", name: "claude-haiku", nickname: "Claude Haiku 4.5" },
          files: [],
          web_search_references: []
        }
      };
      if (spies.mode === "hold") {
        // Starts answering, then waits until the user stops it.
        return new ReadableStream({
          start(controller) {
            controller.enqueue({ type: "start", messageId: "partial-answer" });
            controller.enqueue(session);
            controller.enqueue({ type: "text-start", id: "t" });
            controller.enqueue({ type: "text-delta", id: "t", delta: "Gränsen " });
            abortSignal?.addEventListener("abort", () =>
              controller.error(new DOMException("Aborted", "AbortError"))
            );
          }
        });
      }
      const chunks = [
        { type: "start", messageId: "answer-1" },
        session,
        { type: "text-start", id: "t" },
        { type: "text-delta", id: "t", delta: "Gränsen är 700 000 kr." },
        { type: "text-end", id: "t" },
        { type: "finish" }
      ];
      return new ReadableStream({
        start(controller) {
          for (const chunk of chunks) controller.enqueue(chunk);
          controller.close();
        }
      });
    },
    reconnectToStream: async () => null
  })
}));
vi.mock("@/lib/api/browser", () => ({
  browserApi: {
    GET: vi.fn(async () => ({ data: undefined, response: new Response() })),
    POST: vi.fn(async (path: string, init: { params?: { path?: { session_id?: string } } }) => {
      if (path === "/api/v1/files/") {
        const uploaded = (upload: { id: string; name: string }) => ({
          data: { ...upload, mimetype: "application/pdf", size: 2048 },
          response: new Response()
        });
        if (spies.holdUpload !== null) {
          return new Promise<ReturnType<typeof uploaded>>((resolve) => {
            spies.holdUpload = (upload) => resolve(uploaded(upload));
          });
        }
        return uploaded({ id: "file-1", name: "Policy.pdf" });
      }
      if (path.endsWith("/preflight") && spies.estimate)
        return { data: spies.estimate, response: new Response() };
      if (path.endsWith("/title/")) spies.titled.push(init.params?.path?.session_id ?? "");
      return { data: { name: "Gräns för direktupphandling" }, response: new Response() };
    }),
    PUT: vi.fn(async (path: string, init: { params: { path: unknown }; body: unknown }) => {
      spies.rated.push({ path, params: init.params.path, body: init.body });
      return { data: init.body, response: new Response() };
    }),
    DELETE: vi.fn(),
    PATCH: vi.fn()
  }
}));
vi.mock("@astryxdesign/core/hooks", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@astryxdesign/core/hooks")>()),
  useAnnounce: () => spies.announce
}));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));

afterEach(() => {
  cleanup();
  spies.announce.mockReset();
  spies.sent.length = 0;
  spies.titled.length = 0;
  spies.rated.length = 0;
  spies.mode = "fail";
  spies.holdUpload = null;
  spies.contextStream = null;
  spies.estimate = null;
});

const partner: ChatPartner = {
  type: "assistant",
  id: "assistant-1",
  name: "Upphandlingsassistenten"
};

function Harness({
  onSessionCreated,
  onTitle,
  chatPartner = partner,
  initialMessages,
  modelSelector
}: {
  onSessionCreated?: (id: string) => void;
  onTitle?: (title: string) => void;
  chatPartner?: ChatPartner;
  initialMessages?: EneoUIMessage[];
  modelSelector?: ReactNode;
}) {
  const [activity, setActivity] = useState<ActivityState | null>(null);
  return (
    <ChatView
      partner={chatPartner}
      initialMessages={initialMessages}
      activity={activity}
      onActivityChange={setActivity}
      onSessionCreated={onSessionCreated}
      onTitle={onTitle}
      modelSelector={modelSelector}
    />
  );
}

function ask(question: string) {
  const textarea = screen.getByRole("textbox", { name: /^Fråga / });
  fireEvent.change(textarea, { target: { value: question } });
  fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
}

/** A conversation with a question and its answer. */
const earlierTurn: EneoUIMessage[] = [
  { id: "q0", role: "user", parts: [{ type: "text", text: "Hej" }] },
  { id: "a0", role: "assistant", parts: [{ type: "text", text: "Hej!", state: "done" }] }
];

function renderPdfChat() {
  const appContext = testAppContext({
    limits: {
      attachments: {
        formats: [
          { mimetype: "application/pdf", extensions: ["pdf"], size: 10_000_000, vision: false }
        ]
      }
    }
  });
  const { container } = renderInApp(<Harness />, { appContext });
  return async function attachPdf() {
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    fireEvent.change(input, {
      target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
    });
    return screen.findByRole("list", { name: "1 bilaga bifogad" });
  };
}

describe("ChatView streaming an answer", () => {
  it("says that an answer is coming when the request goes, not while it waits for a model save", async () => {
    spies.mode = "answer";
    let release!: () => void;
    const save = queuePartnerUpdate(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        })
    );
    try {
      renderInApp(<Harness />);
      ask("Vilken gräns gäller?");

      // Waiting behind the save: nothing has been sent, so nothing is announced.
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 50));
      });
      expect(spies.sent).toHaveLength(0);
      expect(spies.announce).not.toHaveBeenCalledWith("Assistenten skriver ett svar");

      await act(async () => {
        release();
        await save;
      });
      await waitFor(() => expect(spies.sent).toHaveLength(1));
      expect(
        spies.announce.mock.calls.filter(([text]) => text === "Assistenten skriver ett svar")
      ).toHaveLength(1);
    } finally {
      // The save queue is module state: never leave it waiting for the next test.
      release();
      await save;
    }
  });

  it("sends a question asked right after a model was picked and the panel closed once that save lands", async () => {
    spies.mode = "answer";
    let release!: () => void;
    const landed = new Promise<void>((resolve) => {
      release = resolve;
    });
    const saved: unknown[] = [];
    const models = [
      { id: "m-1", name: "m-1", nickname: "Modell Ett" },
      { id: "m-2", name: "m-2", nickname: "Modell Två" }
    ] as Schema<"CompletionModelPublic">[];
    try {
      renderInApp(
        <Harness
          modelSelector={
            <ModelReasoningPicker
              assistantId="assistant-closed"
              models={models}
              selectedId="m-1"
              storedLevel={null}
              policyDefaultLevel={null}
              onSave={(change) =>
                queuePartnerUpdate(() => {
                  saved.push(change);
                  return landed;
                })
              }
            />
          }
        />
      );
      fireEvent.click(screen.getByRole("button", { name: "Chattmodell: Modell Ett" }));
      const panel = await screen.findByRole("dialog", { name: "Chattmodell" });
      fireEvent.click(within(panel).getByRole("radio", { name: /Modell Två/ }));
      // Closed before the choice has rested: it is saved now, and the question waits for it.
      fireEvent.keyDown(panel, { key: "Escape" });
      ask("Vilken gräns gäller?");

      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 50));
      });
      expect(saved).toEqual([{ modelId: "m-2" }]);
      expect(spies.sent).toHaveLength(0);

      await act(async () => {
        release();
        await landed;
      });
      await waitFor(() => expect(spies.sent).toHaveLength(1));
    } finally {
      release();
      await awaitPartnerUpdates();
    }
  });

  it("holds a question sent while a picked model still rests until that model is saved", async () => {
    spies.mode = "answer";
    let release!: () => void;
    const landed = new Promise<void>((resolve) => {
      release = resolve;
    });
    const saved: unknown[] = [];
    const models = [
      { id: "m-1", name: "m-1", nickname: "Modell Ett" },
      { id: "m-2", name: "m-2", nickname: "Modell Två" }
    ] as Schema<"CompletionModelPublic">[];
    try {
      renderInApp(
        <Harness
          // In a conversation the composer stays mounted when a question is sent, so only the
          // choice's own place in the save queue can hold the question.
          initialMessages={earlierTurn}
          modelSelector={
            <ModelReasoningPicker
              assistantId="assistant-resting"
              models={models}
              selectedId="m-1"
              storedLevel={null}
              policyDefaultLevel={null}
              onSave={(change) =>
                queuePartnerUpdate(() => {
                  saved.push(change);
                  return landed;
                })
              }
            />
          }
        />
      );
      fireEvent.click(screen.getByRole("button", { name: "Chattmodell: Modell Ett" }));
      const panel = await screen.findByRole("dialog", { name: "Chattmodell" });
      fireEvent.click(within(panel).getByRole("radio", { name: /Modell Två/ }));
      // Sent with the panel still open: the browser closes it only after the click.
      ask("Vilken gräns gäller?");

      // Past the rest: the choice is saved, and the question still waits for that save.
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 400));
      });
      expect(saved).toEqual([{ modelId: "m-2" }]);
      expect(spies.sent).toHaveLength(0);

      await act(async () => {
        release();
        await landed;
      });
      await waitFor(() => expect(spies.sent).toHaveLength(1));
    } finally {
      release();
      await awaitPartnerUpdates();
    }
  });

  describe("a model chosen in the start state while its save is held across the first question", () => {
    /** Two models with levels of their own, both offering "medium". */
    const LEVEL_MODELS = [
      {
        id: "m-1",
        name: "m-1",
        nickname: "Modell Ett",
        reasoning: true,
        supported_model_kwargs: {
          reasoning_effort: { supported: true, control: "select", options: ["low", "medium"] }
        }
      },
      {
        id: "m-2",
        name: "m-2",
        nickname: "Modell Två",
        reasoning: true,
        supported_model_kwargs: {
          reasoning_effort: { supported: true, control: "select", options: ["medium", "high"] }
        }
      }
    ] as Schema<"CompletionModelPublic">[];

    /**
     * The chat as the personal chat runs it: the saves queued, and the stored
     * model read again once a save lands. The first question remounts the composer.
     */
    function SavedChat({ saves }: { saves: { change: unknown; done: Promise<void> }[] }) {
      const [stored, setStored] = useState("m-1");
      return (
        <Harness
          modelSelector={
            <ModelReasoningPicker
              assistantId="assistant-remount"
              models={LEVEL_MODELS}
              selectedId={stored}
              storedLevel={null}
              policyDefaultLevel={null}
              onSave={(change) =>
                queuePartnerUpdate(async () => {
                  const save = saves.shift()!;
                  save.change = change;
                  await save.done;
                  if (change.modelId) setStored(change.modelId);
                })
              }
            />
          }
        />
      );
    }

    function held() {
      let land!: () => void;
      let refuse!: () => void;
      const done = new Promise<void>((resolve, reject) => {
        land = resolve;
        refuse = () => reject(new Error("refused"));
      });
      return { change: undefined as unknown, done, land, refuse };
    }

    const pill = () => screen.getByRole("button", { name: /^Chattmodell: / });
    /** The question went once the saves were done, and its answer is in: nothing runs on after the test. */
    const answered = () => waitFor(() => expect(spies.titled).toHaveLength(1));

    async function chooseModelThenAsk() {
      fireEvent.click(pill());
      const panel = await screen.findByRole("dialog", { name: "Chattmodell" });
      fireEvent.click(within(panel).getByRole("radio", { name: /Modell Två/ }));
      fireEvent.keyDown(panel, { key: "Escape" });
      ask("Vilken gräns gäller?");
      // The question waits for the save, in the conversation the composer moved to.
      await screen.findByRole("log", { name: "Konversation" });
    }

    it("shows the chosen model, still saving, after the composer remounts, and never the old one", async () => {
      spies.mode = "answer";
      const first = held();
      try {
        renderInApp(<SavedChat saves={[first]} />);
        await chooseModelThenAsk();
        expect(pill().getAttribute("aria-label")).toBe("Chattmodell: Modell Två");
        expect(pill().getAttribute("aria-busy")).toBe("true");

        await act(async () => {
          first.land();
          await awaitPartnerUpdates();
        });
        await waitFor(() => expect(pill().getAttribute("aria-busy")).toBeNull());
        expect(pill().getAttribute("aria-label")).toBe("Chattmodell: Modell Två");
        await answered();
      } finally {
        first.land();
        await awaitPartnerUpdates();
        await answered().catch(() => {});
      }
    });

    it.each(["lands", "is refused"])(
      "sends a level chosen after the remount with the model whose save is held, when that save %s",
      async (outcome) => {
        spies.mode = "answer";
        const first = held();
        const second = held();
        const queued = [first, second];
        try {
          renderInApp(<SavedChat saves={queued} />);
          await chooseModelThenAsk();
          // The level has a pill and a menu of its own; a choice closes it and is saved.
          fireEvent.click(screen.getByRole("button", { name: /^Resonemangsnivå: / }));
          const panel = await screen.findByRole("dialog", { name: "Resonemangsnivå" });
          fireEvent.click(within(panel).getByRole("radio", { name: "Medel" }));

          await act(async () => {
            if (outcome === "lands") first.land();
            else first.refuse();
            await first.done.catch(() => {});
          });
          await waitFor(() => expect(second.change).toBeDefined());
          expect([first.change, second.change]).toEqual([
            { modelId: "m-2" },
            { modelId: "m-2", level: "medium" }
          ]);
          await act(async () => second.land());
          await answered();
        } finally {
          first.land();
          second.land();
          await awaitPartnerUpdates();
          await answered().catch(() => {});
        }
      }
    );
  });

  it("renders the answer, announces it once, reports the session and asks for a title", async () => {
    spies.mode = "answer";
    const onSessionCreated = vi.fn();
    const onTitle = vi.fn();
    renderInApp(<Harness onSessionCreated={onSessionCreated} onTitle={onTitle} />);
    ask("Vilken gräns gäller?");

    const log = await screen.findByRole("log", { name: "Konversation" });
    expect(await within(log).findByText("Gränsen är 700 000 kr.")).toBeTruthy();
    expect(within(log).getByText("Claude Haiku 4.5")).toBeTruthy();
    await waitFor(() => expect(spies.announce).toHaveBeenCalledWith("Svaret är klart"));
    // That an answer is coming when the question goes, and once when it is done.
    expect(spies.announce.mock.calls.map(([text]) => text)).toEqual([
      "Assistenten skriver ett svar",
      "Svaret är klart"
    ]);
    expect(onSessionCreated).toHaveBeenCalledWith("session-1");
    await waitFor(() => expect(onTitle).toHaveBeenCalledWith("Gräns för direktupphandling"));
    expect(spies.titled).toEqual(["session-1"]);
    // A new assistant-first send sends the assistant id, not a session.
    expect(spies.sent[0]?.body).toMatchObject({ assistant_id: "assistant-1", session_id: null });
    // Sent and answered: nothing unsent is left for a reload to end.
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(false);
  });

  it("refreshes the partner's history and the recent list once the answer is saved", async () => {
    spies.mode = "answer";
    const queryClient = testQueryClient();
    const history = ["conversations", "assistant", "assistant-1"];
    const recent = recentConversationsQueryOptions(browserApi).queryKey;
    queryClient.setQueryData(history, { pages: [], pageParams: [] });
    queryClient.setQueryData(recent, []);
    renderInApp(<Harness />, { queryClient });
    ask("Vilken gräns gäller?");

    await waitFor(() => expect(queryClient.getQueryState(recent)?.isInvalidated).toBe(true));
    expect(queryClient.getQueryState(history)?.isInvalidated).toBe(true);
  });
});

describe("ChatView rating a streamed answer", () => {
  it("offers no rating while the answer streams", async () => {
    spies.mode = "hold";
    renderInApp(<Harness />);
    ask("Vilken gräns gäller?");
    const log = await screen.findByRole("log", { name: "Konversation" });
    await within(log).findByText(/Gränsen/);
    expect(within(log).queryByRole("group", { name: "Betygsätt svaret" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Stoppa generering" }));
    expect(await screen.findByRole("button", { name: "Skicka meddelande" })).toBeTruthy();
  });

  it("rates the finished answer under the id the backend saved it with", async () => {
    spies.mode = "answer";
    renderInApp(<Harness />);
    ask("Vilken gräns gäller?");
    const log = await screen.findByRole("log", { name: "Konversation" });
    const rating = await within(log).findByRole("group", { name: "Betygsätt svaret" });

    fireEvent.click(within(rating).getByRole("button", { name: "Bra svar" }));

    await waitFor(() => expect(spies.rated).toHaveLength(1));
    expect(spies.rated[0]).toEqual({
      path: "/api/v1/conversations/{session_id}/messages/{message_id}/feedback/",
      params: { session_id: "session-1", message_id: "answer-1" },
      body: { value: 1 }
    });
    await waitFor(() => expect(spies.announce).toHaveBeenCalledWith("Tack för din återkoppling"));
  });
});

describe("ChatView sending", () => {
  it("sends an @-mention to the group chat member it names", async () => {
    spies.mode = "answer";
    renderInApp(
      <Harness
        chatPartner={{
          type: "group-chat",
          id: "group-1",
          name: "Upphandlingsgruppen",
          mentionableAssistants: [{ id: "assistant-9", handle: "juristen" }]
        }}
      />
    );
    fireEvent.click(screen.getByRole("combobox", { name: "Nämn" }));
    fireEvent.click(await screen.findByRole("option", { name: "@juristen" }));
    ask("Är avtalet förenligt med LOU?");
    await waitFor(() => expect(spies.sent).toHaveLength(1));
    expect(spies.sent[0]?.body).toMatchObject({
      group_chat_id: "group-1",
      assistant_id: null,
      tools: { assistants: [{ id: "assistant-9", handle: "juristen" }] }
    });
    // The mention applies to that question only.
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Nämn" }).textContent).toContain("Omnämnanden")
    );
  });

  it("announces a stop and keeps the partial answer when the next question is sent", async () => {
    spies.mode = "hold";
    renderInApp(<Harness />);
    ask("Vilken gräns gäller?");
    const log = await screen.findByRole("log", { name: "Konversation" });
    await within(log).findByText("Gränsen");
    const stop = await screen.findByRole("button", { name: "Stoppa generering" });
    fireEvent.click(stop);
    await screen.findByRole("button", { name: "Skicka meddelande" });
    expect(spies.announce).toHaveBeenCalledWith("Svaret stoppades");
    expect(spies.announce).not.toHaveBeenCalledWith("Svaret är klart");

    spies.mode = "answer";
    ask("Vad är beloppet?");
    await within(log).findByText("Gränsen är 700 000 kr.");
    expect(within(log).getByText("Gränsen")).toBeTruthy();
    expect(spies.sent[1]?.body).toMatchObject({ session_id: "session-1" });
    expect(spies.sent.map(({ text }) => text)).toEqual([
      "Vilken gräns gäller?",
      "Vad är beloppet?"
    ]);
  });
});

describe("ChatView docked composer", () => {
  // WCAG 2.4.11 and decision 16: the composer sits under the conversation,
  // not over it, so nothing focused can hide behind it; the conversation is
  // the scroller the answer is followed in.
  it("docks the composer under the conversation's scroller, never over it", async () => {
    spies.mode = "answer";
    renderInApp(<Harness />);
    ask("Vilken gräns gäller?");

    const log = await screen.findByRole("log", { name: "Konversation" });
    // useChatStreamScroll marks the element it follows the answer in.
    const scroller = document.querySelector('[data-astryx-scroll-anchoring="off"]');
    expect(scroller?.contains(log)).toBe(true);
    const textarea = screen.getByRole("textbox", { name: /^Fråga / });
    expect(scroller?.contains(textarea)).toBe(false);
  });
});

describe("ChatView tool approval on a phone (decision 26)", () => {
  it.each(["approval", "specialist-approval"] as const)(
    "offers one decision and returns the composer for %s",
    async (mode) => {
      spies.mode = mode;
      setViewport("phone");
      renderInApp(<Harness />);
      ask("Hur långt har ärende BN 2026-0412 kommit?");

      const bar = await screen.findByRole("region", {
        name: /vill använda Sök ärende i diariet$/
      });
      expect(screen.queryByRole("textbox", { name: /^Fråga / })).toBeNull();
      expect(within(bar).getByText("arendenummer: BN 2026-0412")).toBeTruthy();
      // Asked once: the card in the conversation shows the call, the bar decides.
      // The bar is docked as soon as the call is known; the card follows with
      // the streamed message, so it is awaited rather than assumed.
      const card = await screen.findByRole("region", { name: "Väntar på godkännande" });
      expect(within(card).queryByRole("button", { name: /^Godkänn/ })).toBeNull();

      fireEvent.click(within(bar).getByRole("button", { name: "Granska Sök ärende i diariet" }));
      const sheet = await screen.findByRole("dialog", { name: "Sök ärende i diariet" });
      expect(within(sheet).getByText("diarium/sok_arende")).toBeTruthy();
      expect(within(sheet).getByRole("button", { name: "Stäng" })).toBeTruthy();

      fireEvent.click(within(bar).getByRole("button", { name: "Godkänn Sök ärende i diariet" }));
      await waitFor(() => expect(screen.getByRole("textbox", { name: /^Fråga / })).toBeTruthy());
      expect(
        within(screen.getByRole("region", { name: "Verktygsgodkännande" })).getByText("Godkänt")
      ).toBeTruthy();
    }
  );

  it("keeps the dock for the decision: an earlier answer's sources do not cover it", async () => {
    spies.mode = "approval";
    setViewport("phone");
    const earlier: EneoUIMessage[] = [
      { id: "q0", role: "user", parts: [{ type: "text", text: "Vilken gräns gäller?" }] },
      {
        id: "a0",
        role: "assistant",
        parts: [
          {
            type: "source-document",
            sourceId: "abcd1234-0000",
            mediaType: "text/plain",
            title: "LOU 19 kap."
          },
          { type: "text", text: 'Gränsen är 700 000 kr<inref id="abcd1234"/>.', state: "done" }
        ] as EneoUIMessage["parts"]
      }
    ];
    renderInApp(<Harness initialMessages={earlier} />);
    ask("Hur långt har ärende BN 2026-0412 kommit?");
    await screen.findByRole("region", { name: /vill använda Sök ärende i diariet$/ });

    const source = within(screen.getByRole("list", { name: "Källor" })).getByRole("button", {
      name: "Källa 1: LOU 19 kap."
    });
    fireEvent.click(source);
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Aktivitet för svaret" })).toBeNull()
    );
    // The focus goes back to what opened the sheet, not to the page.
    await waitFor(() => expect(document.activeElement).toBe(source));
    expect(screen.getByRole("region", { name: /vill använda Sök ärende i diariet$/ })).toBeTruthy();
  });

  it("gives the composer back when the stream breaks while a tool waits", async () => {
    spies.mode = "approval-break";
    setViewport("phone");
    renderInApp(<Harness />);
    ask("Hur långt har ärende BN 2026-0412 kommit?");
    expect(await screen.findByRole("button", { name: "Försök igen" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: /vill använda/ })).toBeNull();
    expect(screen.getByRole("textbox", { name: /^Fråga / })).toBeTruthy();
  });
});

describe("ChatView offline", () => {
  afterEach(() => onlineManager.setOnline(true));

  it("keeps the question and says at the field why it cannot be sent", () => {
    spies.mode = "answer";
    renderInApp(<Harness />);
    act(() => void window.dispatchEvent(new Event("offline")));
    const textarea = screen.getByRole("textbox", { name: /^Fråga / }) as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "Vilken gräns gäller?" } });
    const sentBefore = spies.sent.length;
    fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });

    expect(spies.sent).toHaveLength(sentBefore);
    expect(textarea.value).toBe("Vilken gräns gäller?");
    const description = (textarea.getAttribute("aria-describedby") ?? "")
      .split(" ")
      .map((id) => document.getElementById(id)?.textContent ?? "")
      .join(" ");
    expect(description).toContain("Du är offline. Skicka frågan när du är uppkopplad igen.");
  });
});

describe("ChatView with nobody to answer", () => {
  it.each([
    ["an assistant without a usable model", { ...partner, completionModel: null }],
    [
      "a group chat without assistants",
      { type: "group-chat", id: "group-1", name: "Gruppen", assistantCount: 0 }
    ]
  ] satisfies [string, ChatPartner][])(
    "says so at the field and sends nothing: %s",
    (_, chatPartner) => {
      spies.mode = "answer";
      renderInApp(<Harness chatPartner={chatPartner} />);
      const notice =
        "Ingen AI-modell tillgänglig. Kontakta din administratör för att aktivera modeller.";
      expect(screen.getByText(notice)).toBeTruthy();
      ask("Vilken gräns gäller?");
      expect(spies.sent).toHaveLength(0);
      expect(spies.announce).toHaveBeenCalledWith(notice);
    }
  );

  it.each([
    ["the assistant loses its model", partner, { ...partner, completionModel: null }],
    [
      "the group chat loses its assistants",
      { type: "group-chat", id: "group-1", name: "Gruppen", assistantCount: 2 },
      { type: "group-chat", id: "group-1", name: "Gruppen", assistantCount: 0 }
    ]
  ] satisfies [string, ChatPartner, ChatPartner][])(
    "keeps a failed question and its files when Retry finds nobody to answer: %s",
    async (_, before, after) => {
      vi.stubGlobal(
        "URL",
        Object.assign(URL, { createObjectURL: () => "blob:policy", revokeObjectURL: vi.fn() })
      );
      const appContext = testAppContext({
        limits: {
          attachments: {
            formats: [
              { mimetype: "application/pdf", extensions: ["pdf"], size: 10_000_000, vision: false }
            ]
          }
        }
      });
      const view = renderInApp(<Harness chatPartner={before} />, { appContext });
      fireEvent.change(view.container.querySelector('input[type="file"]')!, {
        target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
      });
      const list = await screen.findByRole("list", { name: "1 bilaga bifogad" });
      await waitFor(() => expect(within(list).queryByText("Laddar upp…")).toBeNull());
      ask("Sammanfatta policyn");
      expect(await screen.findByText("Något gick fel. Försök igen.")).toBeTruthy();
      await screen.findByRole("button", { name: "Ta bort Policy.pdf" });

      // The partner data refreshes while the failure is on screen.
      view.rerender(<Harness chatPartner={after} />);
      spies.mode = "answer";
      fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
      await act(async () => {});

      const notice =
        "Ingen AI-modell tillgänglig. Kontakta din administratör för att aktivera modeller.";
      expect(spies.sent).toHaveLength(1);
      expect(spies.announce).toHaveBeenLastCalledWith(notice);
      const field = screen.getByRole("textbox", { name: /^Fråga / }) as HTMLTextAreaElement;
      expect(field.value).toBe("Sammanfatta policyn");
      expect(document.activeElement).toBe(field);
      expect(screen.getByRole("button", { name: "Ta bort Policy.pdf" })).toBeTruthy();
      vi.unstubAllGlobals();
    }
  );
});

describe("ChatView when the estimate exceeds the context window", () => {
  const field = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / });

  /** Types a draft, reads the warning that it does not fit and closes it. */
  async function draftTooMuch(text: string) {
    spies.estimate = {
      input_tokens: 12_000,
      file_tokens: 0,
      excluded_file_count: 0,
      model_name: "claude-haiku",
      context_window: 10_000,
      context_reserve_tokens: 1000,
      prompt_tokens: 500,
      skill_context_tokens: 0,
      assistant_attachment_tokens: 0
    };
    fireEvent.change(field(), { target: { value: text } });
    const meter = await screen.findByRole(
      "button",
      { name: /^Kontextanvändning:/, expanded: false },
      { timeout: 2000 }
    );
    fireEvent.click(meter);
    await screen.findByText(
      /^Estimatet överskrider kontextfönstret\. Det går fortfarande att skicka/
    );
    fireEvent.click(meter);
    await waitFor(() => expect(meter.getAttribute("aria-expanded")).toBe("false"));
  }

  // As the warning says: it is an estimate, and the provider decides.
  it("sends the question", async () => {
    spies.mode = "answer";
    renderInApp(<Harness />);
    await draftTooMuch("Sammanfatta hela diariet");
    fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent.map(({ text }) => text)).toEqual(["Sammanfatta hela diariet"]);
  });

  it("retries a failed question, and keeps the draft that is too long", async () => {
    renderInApp(<Harness initialMessages={earlierTurn} />);
    ask("Vilken gräns gäller?");
    const retry = await screen.findByRole("button", { name: "Försök igen" });
    await draftTooMuch("Sammanfatta hela diariet");
    spies.mode = "answer";
    fireEvent.click(retry);
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent.map(({ text }) => text)).toEqual([
      "Vilken gräns gäller?",
      "Vilken gräns gäller?"
    ]);
    expect(field().value).toBe("Sammanfatta hela diariet");
  });
});

describe("ChatView when generation fails", () => {
  const TEXT_KEPT = "Det du skrev finns kvar i textfältet.";

  /** Once the answer has begun, the provider finds the question too long. */
  async function refuseAsTooLong() {
    await waitFor(() => expect(spies.contextStream).not.toBeNull());
    await act(async () => {
      spies.contextStream!.enqueue({
        type: "data-error",
        data: { code: 400, reason: "provider_context_window_exceeded" }
      });
      spies.contextStream!.enqueue({ type: "error", errorText: "Backend text" });
      spies.contextStream!.close();
    });
    await screen.findByText(/^Det här är mer än modellen klarar/);
  }

  it("says the session expired when the request is refused, with status and trace id for support", async () => {
    spies.mode = "refused";
    renderInApp(<Harness />);
    ask("Vilken gräns gäller?");

    expect(await screen.findByText("Din session har gått ut. Logga in igen.")).toBeTruthy();
    expect(spies.announce).toHaveBeenCalledWith("Din session har gått ut. Logga in igen.");
    fireEvent.click(screen.getByRole("button", { name: "Visa detaljer" }));
    const list = await screen.findByRole("list", { name: "Tekniska detaljer" });
    expect(
      within(list)
        .getAllByRole("listitem")
        .map((item) => item.textContent)
    ).toEqual(["HTTP-status 401", "Not authenticated", "Spårnings-ID: trace-1"]);
    await expectNoAxeViolations(document.body);
  });

  it("shows and announces the provider reason, preserves partial text, and clears it on retry", async () => {
    spies.mode = "provider";
    renderInApp(<Harness />);
    ask("Vilken gräns gäller?");
    const message =
      "AI-leverantören har driftstörningar och kunde inte svara. Felet ligger hos leverantören, inte i Eneo. Försök igen om en stund eller välj en annan modell.";
    expect(await screen.findByText(message)).toBeTruthy();
    expect(spies.announce).toHaveBeenCalledWith(message);
    expect(screen.getByText("Partial")).toBeTruthy();
    expect(spies.sent).toHaveLength(1);
    spies.mode = "fail";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    expect(await screen.findByText("Något gick fel. Försök igen.")).toBeTruthy();
    expect(screen.queryByText(message)).toBeNull();
    expect(spies.announce).toHaveBeenLastCalledWith("Något gick fel. Försök igen.");
    expect(spies.sent).toHaveLength(2);
  });

  it("never shows a JSON error body", async () => {
    spies.mode = "json";
    renderInApp(<Harness />);
    ask("Vilken gräns gäller?");

    expect(await screen.findByText("Något gick fel. Försök igen.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("{");
    fireEvent.click(screen.getByRole("button", { name: "Visa detaljer" }));
    const list = await screen.findByRole("list", { name: "Tekniska detaljer" });
    expect(within(list).getByText("Not authenticated")).toBeTruthy();
    expect(document.body.textContent).not.toContain("{");
  });

  it("shows and announces the error, keeps the question and retries it", async () => {
    renderInApp(<Harness />);
    ask("Vilken gräns gäller?");

    // A sentence, never the raw error; the original text waits behind "Visa detaljer".
    expect(await screen.findByText("Något gick fel. Försök igen.")).toBeTruthy();
    expect(spies.announce).toHaveBeenCalledWith("Något gick fel. Försök igen.");
    const details = screen.getByRole("button", { name: "Visa detaljer" });
    expect(details.getAttribute("aria-expanded")).toBe("false");
    const region = document.getElementById(details.getAttribute("aria-controls") ?? "")!;
    expect(region.contains(screen.getByText("Tjänsten svarar inte"))).toBe(true);
    fireEvent.click(details);
    expect(details.getAttribute("aria-expanded")).toBe("true");
    const list = within(region).getByRole("list", { name: "Tekniska detaljer" });
    expect(within(list).getByText("Tjänsten svarar inte")).toBeTruthy();
    // The failed first question returns to the composer instead of vanishing.
    await waitFor(() =>
      expect((screen.getByRole("textbox", { name: /^Fråga / }) as HTMLTextAreaElement).value).toBe(
        "Vilken gräns gäller?"
      )
    );

    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await waitFor(() => expect(spies.sent).toHaveLength(2));
    expect(spies.sent.map((call) => call.text)).toEqual([
      "Vilken gräns gäller?",
      "Vilken gräns gäller?"
    ]);
  });

  it("puts the question's attachments back in the composer, previews intact", async () => {
    const revoke = vi.fn();
    vi.stubGlobal(
      "URL",
      Object.assign(URL, { createObjectURL: () => "blob:policy", revokeObjectURL: revoke })
    );
    const appContext = testAppContext({
      limits: {
        attachments: {
          formats: [
            { mimetype: "application/pdf", extensions: ["pdf"], size: 10_000_000, vision: false }
          ]
        }
      }
    });
    const { container } = renderInApp(<Harness />, { appContext });
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    const file = new File(["%PDF"], "Policy.pdf", { type: "application/pdf" });
    fireEvent.change(input, { target: { files: [file] } });
    const attachments = await screen.findByRole("list", { name: "1 bilaga bifogad" });
    await waitFor(() => expect(within(attachments).queryByText("Laddar upp…")).toBeNull());

    ask("Sammanfatta policyn");
    expect(await screen.findByText("Något gick fel. Försök igen.")).toBeTruthy();
    // Back in the composer (it has the remove button; the log's copy does not).
    await screen.findByRole("button", { name: "Ta bort Policy.pdf" });
    const restored = screen.getByRole("list", { name: "1 bilaga bifogad" });
    const preview = within(restored).getByRole("button", { name: /^Förhandsvisning: Policy\.pdf/ });
    expect(preview.hasAttribute("disabled")).toBe(false);
    expect(revoke).not.toHaveBeenCalled();
    // A retry that goes through sends the file again, takes it out of the
    // composer and frees its preview.
    spies.mode = "answer";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await waitFor(() => expect(spies.sent).toHaveLength(2));
    expect(spies.sent[1]?.body).toMatchObject({ files: [{ id: "file-1" }] });
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Ta bort Policy.pdf" })).toBeNull()
    );
    await waitFor(() => expect(revoke).toHaveBeenCalledWith("blob:policy"));
    vi.unstubAllGlobals();
  });

  it("moves the focus from Retry, which goes, to the composer in a started conversation", async () => {
    renderInApp(<Harness initialMessages={earlierTurn} />);
    ask("Vilken gräns gäller?");
    const retry = await screen.findByRole("button", { name: "Försök igen" });
    retry.focus();
    spies.mode = "hold";
    fireEvent.click(retry);
    await screen.findByText("Gränsen");
    expect(retry.isConnected).toBe(false);
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: /^Fråga / }));
  });

  it("restores late-rejected text without reclaiming or reuploading accepted files", async () => {
    const deleteCount = vi.mocked(browserApi.DELETE).mock.calls.length;
    const uploadCount = () =>
      vi.mocked(browserApi.POST).mock.calls.filter((call) => call[0] === "/api/v1/files/").length;
    const uploadsBefore = uploadCount();
    spies.mode = "late-context";
    const appContext = testAppContext({
      limits: {
        attachments: {
          formats: [
            { mimetype: "application/pdf", extensions: ["pdf"], size: 1000000, vision: false }
          ]
        }
      }
    });
    const view = renderInApp(<Harness />, { appContext });
    fireEvent.change(view.container.querySelector('input[type="file"]')!, {
      target: {
        files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })]
      }
    });
    await waitFor(() => expect(screen.queryByText("Laddar upp…")).toBeNull());
    ask("Sammanfatta policyn");
    await refuseAsTooLong();
    expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / }).value).toBe(
      "Sammanfatta policyn"
    );
    expect(screen.getByText(TEXT_KEPT)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Ta bort Policy.pdf" })).toBeNull();
    spies.mode = "answer";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await waitFor(() => expect(spies.sent).toHaveLength(2));
    expect(spies.sent[1]?.body).toMatchObject({ files: [{ id: "file-1" }] });
    expect(uploadCount()).toBe(uploadsBefore + 1);
    view.unmount();
    expect(vi.mocked(browserApi.DELETE).mock.calls.length).toBe(deleteCount);
  });

  it("says that the text is kept until it is cleared, not of what is written instead", async () => {
    spies.mode = "late-context";
    renderInApp(<Harness />);
    ask("Sammanfatta hela protokollet");
    await refuseAsTooLong();
    const field = screen.getByRole("textbox", { name: /^Fråga / });

    fireEvent.change(field, { target: { value: "Sammanfatta" } });
    expect(screen.getByText(TEXT_KEPT)).toBeTruthy();
    fireEvent.change(field, { target: { value: "" } });
    expect(screen.queryByText(TEXT_KEPT)).toBeNull();
    fireEvent.change(field, { target: { value: "Vad kostar ett bygglov?" } });
    expect(screen.queryByText(TEXT_KEPT)).toBeNull();
    // A draft is kept for the next time the chat is opened, here by the next test.
    fireEvent.change(field, { target: { value: "" } });
  });

  it("claims no kept text when the question was only a file", async () => {
    spies.mode = "late-context";
    const attachments = await renderPdfChat()();
    await waitFor(() => expect(within(attachments).queryByText("Laddar upp…")).toBeNull());
    const field = screen.getByRole("textbox", { name: /^Fråga / });
    fireEvent.keyDown(field, { key: "Enter" });
    await refuseAsTooLong();
    expect(screen.queryByText(TEXT_KEPT)).toBeNull();
    fireEvent.change(field, { target: { value: "Vad står det i filen?" } });
    expect(screen.queryByText(TEXT_KEPT)).toBeNull();
  });

  it("clears the empty draft error when a file is attached and sends it alone on Enter", async () => {
    spies.mode = "answer";
    const attachPdf = renderPdfChat();
    const field = screen.getByRole("textbox", { name: /^Fråga / });
    ask("  ");
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(spies.sent).toHaveLength(0);

    const attachments = await attachPdf();
    await waitFor(() => expect(within(attachments).queryByText("Laddar upp…")).toBeNull());
    expect(field.getAttribute("aria-invalid")).toBeNull();
    fireEvent.keyDown(field, { key: "Enter" });
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent).toMatchObject([{ text: "", body: { files: [{ id: "file-1" }] } }]);
    expect(within(screen.getByRole("log")).getByText("Policy.pdf")).toBeTruthy();
  });

  it("waits for a file-only send and retries it with the original file and no text", async () => {
    spies.holdUpload = () => {};
    const attachPdf = renderPdfChat();
    await attachPdf();
    fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
    expect(screen.getByText("Laddar upp bilagor (0 av 1)...")).toBeTruthy();
    expect(spies.sent).toHaveLength(0);
    await act(async () => spies.holdUpload!({ id: "file-1", name: "Policy.pdf" }));
    await screen.findByRole("button", { name: "Ta bort Policy.pdf" });
    const request = { text: "", body: { files: [{ id: "file-1" }] } };
    expect(spies.sent).toMatchObject([request]);
    spies.mode = "answer";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent).toMatchObject([request, request]);
  });

  it("sends a question with uploads still running and issues the request once they are done", async () => {
    vi.stubGlobal(
      "URL",
      Object.assign(URL, { createObjectURL: () => "blob:policy", revokeObjectURL: vi.fn() })
    );
    spies.mode = "answer";
    spies.holdUpload = () => {};
    const attachPdf = renderPdfChat();
    await attachPdf();

    ask("Sammanfatta policyn");
    // The question is in the conversation at once, with its upload on it,
    // while nothing has been sent and the composer is clear.
    const question = await screen.findByText("Sammanfatta policyn");
    expect(question).toBeTruthy();
    expect(screen.getByText("Laddar upp bilagor (0 av 1)...")).toBeTruthy();
    expect(spies.sent).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "Ta bort Policy.pdf" })).toBeNull();
    expect(screen.getByRole("button", { name: "Stoppa generering" })).toBeTruthy();

    await act(async () => {
      spies.holdUpload!({ id: "file-1", name: "Policy.pdf" });
    });
    await waitFor(() => expect(spies.sent).toHaveLength(1));
    expect(spies.sent[0]?.body).toMatchObject({ files: [{ id: "file-1" }] });
    expect(await screen.findByText("Gränsen är 700 000 kr.")).toBeTruthy();
    expect(screen.queryByText(/Laddar upp bilagor/)).toBeNull();
    vi.unstubAllGlobals();
  });

  it("takes a waiting question back and restores the draft when it is stopped", async () => {
    vi.stubGlobal(
      "URL",
      Object.assign(URL, { createObjectURL: () => "blob:policy", revokeObjectURL: vi.fn() })
    );
    spies.holdUpload = () => {};
    const attachPdf = renderPdfChat();
    await attachPdf();

    ask("Sammanfatta policyn");
    await screen.findByText("Laddar upp bilagor (0 av 1)...");
    fireEvent.click(screen.getByRole("button", { name: "Stoppa generering" }));

    // Back to the start state with the draft and its attachment in the composer.
    await waitFor(() =>
      expect((screen.getByRole("textbox", { name: /^Fråga / }) as HTMLTextAreaElement).value).toBe(
        "Sammanfatta policyn"
      )
    );
    expect(screen.getByRole("button", { name: "Ta bort Policy.pdf" })).toBeTruthy();
    expect(screen.queryByText(/Laddar upp bilagor/)).toBeNull();
    // The upload finishing later sends nothing by itself.
    await act(async () => {
      spies.holdUpload!({ id: "file-1", name: "Policy.pdf" });
    });
    expect(spies.sent).toHaveLength(0);
    vi.unstubAllGlobals();
  });

  it("takes a question waiting for a model save back, its attachment included, when it is stopped", async () => {
    const revoke = vi.fn();
    vi.stubGlobal(
      "URL",
      Object.assign(URL, { createObjectURL: () => "blob:policy", revokeObjectURL: revoke })
    );
    spies.mode = "answer";
    let release!: () => void;
    const save = queuePartnerUpdate(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        })
    );
    try {
      const appContext = testAppContext({
        limits: {
          attachments: {
            formats: [
              { mimetype: "application/pdf", extensions: ["pdf"], size: 10_000_000, vision: false }
            ]
          }
        }
      });
      const { container } = renderInApp(<Harness />, { appContext });
      const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
      fireEvent.change(input, {
        target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
      });
      const attachments = await screen.findByRole("list", { name: "1 bilaga bifogad" });
      await waitFor(() => expect(within(attachments).queryByText("Laddar upp…")).toBeNull());

      ask("Sammanfatta policyn");
      // Waiting behind the save, the question has taken its attachment along.
      expect(screen.queryByRole("button", { name: "Ta bort Policy.pdf" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Stoppa generering" }));

      expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / }).value).toBe(
        "Sammanfatta policyn"
      );
      expect(screen.getByRole("button", { name: "Ta bort Policy.pdf" })).toBeTruthy();
      expect(revoke).not.toHaveBeenCalled();
      // The save landing later sends nothing.
      await act(async () => {
        release();
        await save;
      });
      expect(spies.sent).toHaveLength(0);
    } finally {
      // The save queue is module state: never leave it waiting for the next test.
      release();
      await save;
      vi.unstubAllGlobals();
    }
  });

  it("keeps a first question in the conversation, and the focus in its composer, from its uploads through a model save", async () => {
    vi.stubGlobal(
      "URL",
      Object.assign(URL, { createObjectURL: () => "blob:policy", revokeObjectURL: vi.fn() })
    );
    spies.mode = "answer";
    spies.holdUpload = () => {};
    let release!: () => void;
    const saving = new Promise<void>((resolve) => (release = resolve));
    let save = Promise.resolve();
    try {
      const appContext = testAppContext({
        limits: {
          attachments: {
            formats: [
              { mimetype: "application/pdf", extensions: ["pdf"], size: 10_000_000, vision: false }
            ]
          }
        }
      });
      const { container } = renderInApp(<Harness />, { appContext });
      const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
      fireEvent.change(input, {
        target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
      });
      await screen.findByRole("list", { name: "1 bilaga bifogad" });
      ask("Sammanfatta policyn");
      await screen.findByText("Laddar upp bilagor (0 av 1)...");
      const composer = screen.getByRole("textbox", { name: /^Fråga / });
      expect(document.activeElement).toBe(composer);

      // A model switch is being saved when the upload lands: the question waits on, in view.
      save = queuePartnerUpdate(() => saving);
      await act(async () => {
        spies.holdUpload!({ id: "file-1", name: "Policy.pdf" });
      });
      const log = screen.getByRole("log", { name: "Konversation" });
      expect(within(log).getByText("Sammanfatta policyn")).toBeTruthy();
      // Its file is shown, but not as a control: the stored message replaces it.
      expect(within(log).getByText("Policy.pdf")).toBeTruthy();
      expect(within(log).queryByRole("button", { name: /Policy\.pdf/ })).toBeNull();
      expect(screen.queryByText(/Laddar upp bilagor/)).toBeNull();
      expect(document.activeElement).toBe(composer);
      expect(spies.sent).toHaveLength(0);

      await act(async () => {
        release();
        await save;
      });
      await waitFor(() => expect(spies.sent).toHaveLength(1));
      expect(spies.sent[0]?.body).toMatchObject({ files: [{ id: "file-1" }] });
      expect(await within(log).findByText("Gränsen är 700 000 kr.")).toBeTruthy();
      expect(within(log).getAllByText("Sammanfatta policyn")).toHaveLength(1);
      expect(within(log).getByRole("button", { name: /Policy\.pdf/ })).toBeTruthy();
      expect(document.activeElement).toBe(composer);
    } finally {
      // The save queue is module state: never leave it waiting for the next test.
      release();
      await save;
      vi.unstubAllGlobals();
    }
  });

  it("sends nothing, and lets its attachment go, when the view goes while the question waits for a model save", async () => {
    const revoke = vi.fn();
    vi.stubGlobal(
      "URL",
      Object.assign(URL, { createObjectURL: () => "blob:policy", revokeObjectURL: revoke })
    );
    spies.mode = "answer";
    let release!: () => void;
    const saving = new Promise<void>((resolve) => (release = resolve));
    const save = queuePartnerUpdate(() => saving);
    try {
      const appContext = testAppContext({
        limits: {
          attachments: {
            formats: [
              { mimetype: "application/pdf", extensions: ["pdf"], size: 10_000_000, vision: false }
            ]
          }
        }
      });
      const view = renderInApp(<Harness />, { appContext });
      const input = view.container.querySelector<HTMLInputElement>('input[type="file"]')!;
      fireEvent.change(input, {
        target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
      });
      const attachments = await screen.findByRole("list", { name: "1 bilaga bifogad" });
      await waitFor(() => expect(within(attachments).queryByText("Laddar upp…")).toBeNull());
      ask("Sammanfatta policyn");
      const deletes = vi.mocked(browserApi.DELETE).mock.calls.length;
      view.unmount();
      expect(revoke).not.toHaveBeenCalled();

      // The save lands after the view has gone: the question is not sent, as one
      // waiting for its uploads, and its file goes with it.
      await act(async () => {
        release();
        await save;
      });
      expect(spies.sent).toHaveLength(0);
      expect(revoke).toHaveBeenCalledWith("blob:policy");
      expect(vi.mocked(browserApi.DELETE).mock.calls.slice(deletes)).toEqual([
        ["/api/v1/files/{id}/", { params: { path: { id: "file-1" } } }]
      ]);
    } finally {
      // The save queue is module state: never leave it waiting for the next test.
      release();
      await save;
      vi.unstubAllGlobals();
    }
  });
});
