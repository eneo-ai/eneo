// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { onlineManager } from "@tanstack/react-query";
import { useState, type ComponentProps } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { browserApi } from "@/lib/api/browser";
import { recentConversationsQueryOptions } from "@/lib/api/conversations";
import { mapSessionMessages } from "@/lib/chat/map-session";
import type { ChatPartner, EneoUIMessage } from "@/lib/chat/types";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp, testAppContext, testQueryClient } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { ChatView, type ActivityState } from "./chat-view";
import type { Schema } from "@/lib/api/models";
import { toast } from "@/lib/toast";
import { useSidePanelStore } from "./side-panel/use-side-panel";
import { ModelReasoningPicker } from "./model-reasoning-picker";
import { awaitPartnerUpdates, queuePartnerUpdate } from "./partner-updates";
import { clearChatDrafts } from "./use-chat-draft";

const spies = vi.hoisted(() => ({
  announce: vi.fn(),
  overLimit: false,
  sent: [] as { text: string; body: unknown }[],
  mode: "fail" as
    | "fail"
    | "refused"
    | "json"
    | "answer"
    | "new-card"
    | "broken-after-card"
    | "hold"
    | "approval"
    | "approval-break"
    | "specialist-approval"
    | "provider"
    | "tool"
    | "late-context",
  contextStream: null as ReadableStreamDefaultController<Record<string, unknown>> | null,
  titled: [] as string[],
  rated: [] as { path: string; params: unknown; body: unknown }[],
  /** While set, the files upload waits for the test to finish it. */
  holdUpload: null as null | ((upload: { id: string; name: string } | null) => void)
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
      const messageId = `answer-${spies.sent.length}`;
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
            controller.enqueue({ type: "start", messageId });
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
      if (spies.mode === "hold") {
        // Starts answering, then waits until the user stops it.
        return new ReadableStream({
          start(controller) {
            controller.enqueue({ type: "start", messageId });
            controller.enqueue({ type: "text-start", id: "t" });
            controller.enqueue({ type: "text-delta", id: "t", delta: "Gränsen " });
            abortSignal?.addEventListener("abort", () =>
              controller.error(new DOMException("Aborted", "AbortError"))
            );
          }
        });
      }
      const newCard = spies.mode === "new-card" || spies.mode === "broken-after-card";
      const chunks = [
        { type: "start", messageId },
        {
          type: "data-session",
          data: {
            session_id: "session-1",
            completion_model: { id: "m", name: "claude-haiku", nickname: "Claude Haiku 4.5" },
            files: [],
            web_search_references: []
          }
        },
        ...(newCard
          ? [
              {
                type: "tool-input-available",
                toolCallId: "ask-2",
                toolName: "ask_user",
                input: {},
                dynamic: true,
                providerMetadata: recipientMetadata
              },
              {
                type: "tool-output-available",
                toolCallId: "ask-2",
                output: { status: "succeeded" },
                dynamic: true
              }
            ]
          : []),
        ...(spies.mode === "tool"
          ? [
              {
                type: "tool-input-available",
                toolCallId: "call-1",
                toolName: "move_step",
                input: { step_id: "step-2", position: 1 },
                dynamic: true
              },
              {
                type: "tool-output-available",
                toolCallId: "call-1",
                output: { content: [], structuredContent: { draft_revision: 5 } },
                dynamic: true
              }
            ]
          : []),
        { type: "text-start", id: "t" },
        { type: "text-delta", id: "t", delta: "Gränsen är 700 000 kr." },
        { type: "text-end", id: "t" },
        spies.mode === "broken-after-card"
          ? { type: "error", errorText: "Avbrutet" }
          : { type: "finish" }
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
      if (path === "/api/v1/conversations/preflight" && spies.overLimit) {
        return { data: { input_tokens: 2000, max_input_tokens: 1000 }, response: new Response() };
      }
      if (path === "/api/v1/files/") {
        const uploaded = (upload: { id: string; name: string }) => ({
          data: { ...upload, mimetype: "application/pdf", size: 2048 },
          response: new Response()
        });
        if (spies.holdUpload !== null) {
          return new Promise<ReturnType<typeof uploaded>>((resolve, reject) => {
            spies.holdUpload = (upload) =>
              upload ? resolve(uploaded(upload)) : reject(new Error("Upload failed"));
          });
        }
        return uploaded({ id: "file-1", name: "Policy.pdf" });
      }
      if (path.endsWith("/title/")) spies.titled.push(init.params?.path?.session_id ?? "");
      return { data: { name: "Gräns för direktupphandling" }, response: new Response() };
    }),
    PUT: vi.fn(async (path: string, init: { params: { path: unknown }; body: unknown }) => {
      spies.rated.push({ path, params: init.params.path, body: init.body });
      return { data: init.body, response: new Response() };
    }),
    DELETE: vi.fn(async () => ({ response: new Response(null, { status: 204 }) })),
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
  vi.unstubAllGlobals();
  clearChatDrafts();
  spies.announce.mockReset();
  spies.overLimit = false;
  spies.sent.length = 0;
  spies.titled.length = 0;
  spies.rated.length = 0;
  spies.mode = "fail";
  spies.holdUpload = null;
  spies.contextStream = null;
});

const partner: ChatPartner = {
  type: "assistant",
  id: "assistant-1",
  name: "Upphandlingsassistenten"
};

type HarnessProps = Omit<
  ComponentProps<typeof ChatView>,
  "partner" | "initialSessionId" | "activity" | "onActivityChange"
> & { chatPartner?: ChatPartner };

function Harness({ chatPartner = partner, ...props }: HarnessProps) {
  const [activity, setActivity] = useState<ActivityState | null>(null);
  return (
    <ChatView
      {...props}
      partner={chatPartner}
      initialSessionId={props.conversation?.key}
      activity={activity}
      onActivityChange={setActivity}
    />
  );
}

function setupPdfUpload(size = 10_000_000) {
  const revoke = vi.fn();
  vi.stubGlobal(
    "URL",
    class extends URL {
      static override createObjectURL() {
        return "blob:policy";
      }
      static override revokeObjectURL = revoke;
    }
  );
  const appContext = testAppContext({
    limits: {
      attachments: {
        formats: [{ mimetype: "application/pdf", extensions: ["pdf"], size, vision: false }]
      }
    }
  });
  return { appContext, revoke };
}

function ask(question: string) {
  const textarea = screen.getByRole("textbox", { name: /^Fråga / });
  fireEvent.change(textarea, { target: { value: question } });
  fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
}

function wouldWarn() {
  return !window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
}

async function rejectAfterSession() {
  await waitFor(() => expect(spies.contextStream).not.toBeNull());
  await act(async () => {
    spies.contextStream!.enqueue({ type: "data-error", data: { code: 9003 } });
    spies.contextStream!.enqueue({ type: "error", errorText: "Context window exceeded" });
    spies.contextStream!.close();
  });
  await screen.findByText(/Din input är för stor för denna modell/);
}

/** A saved conversation whose last answer ends with a question to the person. */
const recipientMetadata = {
  eneo: {
    server_name: "questions",
    is_internal: true,
    result_status: "succeeded",
    structured_content: {
      question: "Vem ska läsa PM:et?",
      header: "Mottagare",
      options: [
        { label: "Nämnden", description: "Beslutsunderlag." },
        { label: "Ledningen", description: null }
      ],
      multi_select: false
    }
  }
};

const askedForRecipient: EneoUIMessage[] = [
  { id: "q1", role: "user", parts: [{ type: "text", text: "Skriv en PM" }] },
  {
    id: "a1",
    role: "assistant",
    parts: [
      { type: "text", text: "En sak först.", state: "done" },
      {
        type: "dynamic-tool",
        toolName: "ask_user",
        toolCallId: "ask-1",
        state: "output-available",
        input: {},
        output: { status: "succeeded" },
        providerMetadata: recipientMetadata
      } as EneoUIMessage["parts"][number]
    ]
  }
];

describe("ChatView with a question to answer", () => {
  it("leaves a blocked message and the separate card answer untouched until an explicit send", async () => {
    const reason = "Vänta tills inställningen har sparats.";
    const conversation = { key: "blocked-answer" };
    const view = renderInApp(
      <Harness
        conversation={conversation}
        initialMessages={askedForRecipient}
        sendUnavailable={reason}
      />
    );
    const field = screen.getByRole("textbox", { name: "Eget svar eller tillägg" });
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.change(field, { target: { value: "Ett tillägg" } });
    const reply = screen.getByRole("button", { name: "Svara", description: reason });
    expect(reply.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(reply);
    fireEvent.keyDown(field, { key: "Enter" });
    expect(spies.announce.mock.calls.filter(([text]) => text === reason)).toHaveLength(1);
    ask("Mitt utkast");
    expect(spies.sent).toHaveLength(0);
    expect(screen.getByDisplayValue("Mitt utkast")).toBeTruthy();
    expect(screen.getByDisplayValue("Ett tillägg")).toBe(field);
    expect(spies.announce).toHaveBeenCalledWith(reason);

    view.rerender(<Harness conversation={conversation} initialMessages={askedForRecipient} />);
    expect(spies.sent).toHaveLength(0);
    expect(screen.getByRole("radio", { name: /Nämnden/, checked: true })).toBeTruthy();
    expect(reply.getAttribute("aria-disabled")).not.toBe("true");
    fireEvent.click(reply);
    await waitFor(() => expect(spies.sent).toHaveLength(1));
    expect(spies.sent[0]?.text).toContain("Ett tillägg");
  });

  it("keeps the answer to a flow question until a separate message is confirmed", async () => {
    spies.mode = "answer";
    const context = { hint: "Fråga ändrar inget.", readOnly: false };
    renderInApp(
      <Harness
        initialMessages={askedForRecipient}
        answerContext={context}
        flowDraftEditingAllowed={false}
      />
    );
    const answer = screen.getByRole("textbox", { name: "Eget svar eller tillägg" });
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.change(answer, { target: { value: "Bara ett utkast" } });
    const text = "Förklara steg 2 i skissen.";
    ask(text);
    const dialog = await screen.findByRole("alertdialog");
    expect(spies.sent).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole("button", { name: "Fortsätt svara" }));
    await waitFor(() => expect(document.activeElement).toBe(answer));
    expect(screen.getByDisplayValue("Bara ett utkast")).toBe(answer);
    expect(screen.getByDisplayValue(text)).toBeTruthy();
    expect(screen.getByRole("radio", { name: /Nämnden/, checked: true })).toBeTruthy();

    ask(text);
    fireEvent.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Skicka utan mitt svar"
      })
    );
    await waitFor(() => expect(spies.sent).toHaveLength(1));
    expect(spies.sent[0]?.text).toBe(text);
    expect(spies.sent[0]?.body).toMatchObject({ flow_draft_editing_allowed: false });
  });

  it("does not interrupt a follow-up when only whitespace is left in the answer", async () => {
    spies.mode = "answer";
    const work = vi.fn();
    renderInApp(
      <Harness
        initialMessages={askedForRecipient}
        answerContext={{ hint: "Fråga", readOnly: false }}
        onWorkChange={work}
      />
    );
    fireEvent.change(screen.getByRole("textbox", { name: "Eget svar eller tillägg" }), {
      target: { value: " \n " }
    });
    expect(work).not.toHaveBeenCalled();
    ask("Visa en ny skiss");
    await waitFor(() => expect(spies.sent[0]?.text).toBe("Visa en ny skiss"));
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("withdraws a conflicting send if flow editing permissions change", async () => {
    const common = {
      initialMessages: askedForRecipient,
      answerContext: { hint: "Fråga", readOnly: false }
    };
    const view = renderInApp(<Harness {...common} flowDraftEditingAllowed={false} />);
    fireEvent.change(screen.getByRole("textbox", { name: "Eget svar eller tillägg" }), {
      target: { value: "Mina val" }
    });
    ask("Nästa steg");
    expect(await screen.findByRole("alertdialog")).toBeTruthy();
    view.rerender(<Harness {...common} flowDraftEditingAllowed />);
    expect(screen.queryByRole("button", { name: "Skicka utan mitt svar" })).toBeNull();
    expect(spies.sent).toHaveLength(0);
    expect(screen.getByDisplayValue("Mina val")).toBeTruthy();
    expect(screen.getByDisplayValue("Nästa steg")).toBeTruthy();
  });

  it.each([true, false])(
    "only confirms the same attachments when an upload settles (%s)",
    async (success) => {
      spies.mode = "answer";
      spies.holdUpload = () => {};
      const { appContext } = setupPdfUpload();
      const { container } = renderInApp(
        <Harness
          initialMessages={askedForRecipient}
          answerContext={{ hint: "Fråga", readOnly: false }}
        />,
        { appContext }
      );
      fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
      fireEvent.change(container.querySelector('input[type="file"]')!, {
        target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
      });
      await screen.findByRole("list", { name: "1 bilaga bifogad" });
      ask("Visa en skiss av bilagan");
      const dialog = within(await screen.findByRole("alertdialog"));
      await act(async () =>
        spies.holdUpload!(success ? { id: "file-1", name: "Policy.pdf" } : null)
      );
      const confirm = { name: "Skicka utan mitt svar" };
      if (success) {
        fireEvent.click(dialog.getByRole("button", confirm));
        await waitFor(() =>
          expect(spies.sent[0]?.body).toMatchObject({ files: [{ id: "file-1" }] })
        );
      } else {
        await waitFor(() => expect(dialog.queryByRole("button", confirm)).toBeNull());
        expect(spies.sent).toHaveLength(0);
        expect(screen.getByDisplayValue("Visa en skiss av bilagan")).toBeTruthy();
      }
    }
  );

  it("holds the view for a choice without focus and releases it only after the last edit", () => {
    const work = vi.fn();
    renderInApp(<Harness initialMessages={askedForRecipient} onWorkChange={work} />);
    expect(work).not.toHaveBeenCalled();
    expect(wouldWarn()).toBe(false);
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    expect(work).toHaveBeenLastCalledWith(true);
    expect(wouldWarn()).toBe(true);
    const field = screen.getByRole("textbox", { name: "Eget svar eller tillägg" });
    fireEvent.change(field, { target: { value: "Ett tillägg" } });
    fireEvent.click(screen.getByRole("button", { name: "Rensa val" }));
    expect(work).toHaveBeenCalledTimes(1);
    expect(wouldWarn()).toBe(true);
    fireEvent.change(field, { target: { value: "" } });
    expect(work).toHaveBeenLastCalledWith(false);
    expect(wouldWarn()).toBe(false);
    expect(spies.sent).toHaveLength(0);
  });

  it("shows the last answer's question above the composer and sends the pick as the next message", async () => {
    spies.mode = "answer";
    renderInApp(<Harness initialMessages={askedForRecipient} />);
    expect(spies.announce).toHaveBeenCalledWith("Assistenten frågar: Vem ska läsa PM:et?");
    expect(screen.getByRole("heading", { name: "Vem ska läsa PM:et?" })).toBeTruthy();

    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    expect(spies.sent).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Svara" }));

    await waitFor(() => expect(spies.sent[0]?.text).toBe("Nämnden"));
    expect(spies.sent[0]?.body).toMatchObject({ allow_questions: true });
    expect(wouldWarn()).toBe(false);
    // The prompt is gone. The question stays in the conversation.
    await waitFor(() =>
      expect(screen.queryByRole("heading", { name: "Vem ska läsa PM:et?" })).toBeNull()
    );
    const log = await screen.findByRole("log", { name: "Konversation" });
    expect(within(log).getByText("Vem ska läsa PM:et?")).toBeTruthy();
    expect(await within(log).findByText("Gränsen är 700 000 kr.")).toBeTruthy();
  });

  it("keeps a previous question on the assistant turn after a saved change of topic", () => {
    const change: EneoUIMessage = {
      id: "q2",
      role: "user",
      parts: [{ type: "text", text: "Vi byter ämne." }]
    };
    renderInApp(<Harness initialMessages={[...askedForRecipient, change]} />);
    const log = screen.getByRole("log", { name: "Konversation" });
    const question = within(log).getByText("Vem ska läsa PM:et?");
    const next = within(log).getAllByText("Ditt meddelande").at(-1)!;
    expect(question.compareDocumentPosition(next) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it("sets a card aside while a separate send waits and restores it unchanged on Stop", async () => {
    let release!: () => void;
    const pending = new Promise<void>((done) => (release = done));
    const save = queuePartnerUpdate(() => pending);
    try {
      renderInApp(<Harness initialMessages={askedForRecipient} />);
      fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
      fireEvent.change(screen.getByRole("textbox", { name: "Eget svar eller tillägg" }), {
        target: { value: "Ett tillägg" }
      });
      ask("Vi byter ämne.");
      expect(screen.queryByRole("button", { name: "Svara" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Stoppa och ändra" }));
      expect(document.activeElement).toBe(screen.getByDisplayValue("Vi byter ämne."));
      expect(
        spies.announce.mock.calls.filter(([text]) => text.includes("Vem ska läsa PM:et?"))
      ).toHaveLength(1);
      expect(screen.getByDisplayValue("Ett tillägg")).toBeTruthy();
      expect(screen.getByRole("radio", { name: /Nämnden/, checked: true })).toBeTruthy();
    } finally {
      release();
      await save;
    }
    expect(spies.sent).toHaveLength(0);
  });

  it("declines interactive suggestions while waiting instead of adding them to a returned message", async () => {
    const accepted = vi.fn();
    function Offer() {
      const panel = useSidePanelStore()!;
      return (
        <button type="button" onClick={() => accepted(panel.suggestMessage("Ett tillägg"))}>
          Lägg till
        </button>
      );
    }
    let release!: () => void;
    const pending = new Promise<void>((done) => (release = done));
    const save = queuePartnerUpdate(() => pending);
    try {
      renderInApp(<Harness initialMessages={askedForRecipient} modelSelector={<Offer />} />);
      ask("Min fråga");
      const offer = screen.getByRole("button", { name: "Lägg till" });
      fireEvent.click(offer);
      expect(accepted).toHaveBeenLastCalledWith(false);
      fireEvent.click(screen.getByRole("button", { name: "Stoppa och ändra" }));
      expect(screen.getByDisplayValue("Min fråga")).toBeTruthy();
      fireEvent.click(offer);
      expect(accepted).toHaveBeenLastCalledWith(true);
      expect(screen.getByDisplayValue(/Min fråga.*Ett tillägg/)).toBeTruthy();
    } finally {
      release();
      await save;
    }
    expect(spies.sent).toHaveLength(0);
  });

  it.each(["stop", "changed"])("returns an unsent card to its own field (%s)", async (reason) => {
    let release!: () => void;
    const pending = new Promise<void>((done) => (release = done));
    const save = queuePartnerUpdate(() => pending);
    const warning = vi.spyOn(toast, "warning").mockReturnValue("test");
    let hold: string | undefined;
    try {
      renderInApp(<Harness initialMessages={askedForRecipient} recheckSend={() => hold} />);
      fireEvent.change(screen.getByRole("textbox", { name: /^Fråga / }), {
        target: { value: "Eget utkast" }
      });
      fireEvent.change(screen.getByRole("textbox", { name: "Eget svar eller tillägg" }), {
        target: { value: "Nytt svar" }
      });
      fireEvent.click(screen.getByRole("button", { name: "Svara" }));
      const stop = screen.getByRole("button", { name: "Stoppa och ändra" });
      if (reason === "stop") fireEvent.click(stop);
      // The settings cache can change in the same tick as the wait ends,
      // ahead of React's next render of the hold.
      await act(async () => {
        if (reason === "changed") hold = "Kontrollera läget igen.";
        release();
        await save;
      });
      expect(spies.sent).toHaveLength(0);
      const answer = screen.getByDisplayValue("Nytt svar");
      if (reason === "stop") expect(document.activeElement).toBe(answer);
      else expect(warning).toHaveBeenCalledWith(hold);
      expect(screen.getByDisplayValue("Eget utkast")).toBeTruthy();
      expect(screen.getByRole("button", { name: "Svara" })).toBeTruthy();
    } finally {
      warning.mockRestore();
      release();
      await save;
    }
  });

  it.each(["fail", "late-context", "interrupted", "hold"] as const)(
    "keeps the unsent card draft when a separate message fails or stops (%s)",
    async (failure) => {
      spies.mode = failure === "interrupted" ? "late-context" : failure;
      renderInApp(<Harness initialMessages={askedForRecipient} />);
      fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
      const answer = () =>
        screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Eget svar eller tillägg" });
      fireEvent.change(answer(), { target: { value: "Ett tillägg" } });
      ask("Vi byter ämne.");
      if (failure === "late-context") await rejectAfterSession();
      if (failure === "interrupted") {
        await waitFor(() => expect(spies.contextStream).not.toBeNull());
        await act(async () => spies.contextStream!.error(new Error("Anslutningen bröts")));
      }
      if (failure === "hold") {
        fireEvent.click(await screen.findByRole("button", { name: "Stoppa generering" }));
      }
      await screen.findByDisplayValue("Ett tillägg");
      expect(answer().value).toBe("Ett tillägg");
      expect(screen.getByRole("radio", { name: /Nämnden/, checked: true })).toBeTruthy();
      spies.mode = "answer";
      fireEvent.change(answer(), { target: { value: "Nytt tillägg" } });
      fireEvent.click(screen.getByRole("button", { name: "Svara" }));
      await screen.findByText("Gränsen är 700 000 kr.");
      expect(spies.sent.map((item) => item.text)).toEqual([
        "Vi byter ämne.",
        "Nämnden\n\nNytt tillägg"
      ]);
      if (failure === "fail" || failure === "late-context") {
        expect(screen.getByDisplayValue("Vi byter ämne.")).toBeTruthy();
      }
    }
  );

  it("does not revive a draft superseded by a newer question on an interrupted turn", async () => {
    renderInApp(<Harness initialMessages={askedForRecipient} />);
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    spies.mode = "late-context";
    ask("En annan fråga");
    await rejectAfterSession();
    spies.mode = "broken-after-card";
    ask("Be om fler uppgifter");
    await screen.findByRole("radio", { name: /Nämnden/, checked: false });
    spies.contextStream = null;
    spies.mode = "late-context";
    ask("Nästa fråga");
    await waitFor(() => expect(spies.contextStream).not.toBeNull());
    await act(async () => spies.contextStream!.error(new Error("Anslutningen bröts")));
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.getByRole("button", { name: "Försök igen" })).toBeTruthy();
  });

  it("keeps the recovered answer when a separate message also exceeds the limit", async () => {
    spies.mode = "late-context";
    const view = renderInApp(
      <Harness initialMessages={askedForRecipient} flowDraftEditingAllowed={false} />
    );
    const answer = screen.getByRole("textbox", { name: "Eget svar eller tillägg" });
    fireEvent.change(answer, { target: { value: "Eget svar till nämnden" } });
    fireEvent.keyDown(answer, { key: "Enter" });
    await rejectAfterSession();
    view.rerender(<Harness initialMessages={askedForRecipient} flowDraftEditingAllowed />);
    spies.contextStream = null;
    ask("En annan fråga");
    await rejectAfterSession();
    expect(screen.getByDisplayValue("En annan fråga")).toBeTruthy();

    // Retrying the card from the keyboard must not inherit the separate message's mode.
    spies.mode = "answer";
    fireEvent.keyDown(screen.getByDisplayValue("Eget svar till nämnden"), { key: "Enter" });
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent).toMatchObject([
      { text: "Eget svar till nämnden", body: { flow_draft_editing_allowed: false } },
      { text: "En annan fråga", body: { flow_draft_editing_allowed: true } },
      { text: "Eget svar till nämnden", body: { flow_draft_editing_allowed: false, files: [] } }
    ]);
    expect(screen.getByDisplayValue("En annan fråga")).toBeTruthy();
  });

  it("reopens a late-rejected answer in its own card and sends only the revision", async () => {
    spies.mode = "late-context";
    const view = renderInApp(
      <Harness initialMessages={askedForRecipient} flowDraftEditingAllowed={false} />
    );
    const answer = () =>
      screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Eget svar eller tillägg" });
    const note = "  Ett långt tillägg\nmed två rader  ";
    fireEvent.change(screen.getByRole("textbox", { name: /^Fråga / }), {
      target: { value: "Eget utkast" }
    });
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.change(answer(), { target: { value: note } });
    fireEvent.keyDown(answer(), { key: "Enter" });
    await rejectAfterSession();
    expect(screen.getByText(/Ditt svar finns kvar/)).toBeTruthy();
    expect(screen.getByText(/Prova att korta det/)).toBeTruthy();

    const log = within(screen.getByRole("log", { name: "Konversation" }));
    expect(log.getByText("Vem ska läsa PM:et?")).toBeTruthy();
    expect(await log.findByText(/Ett långt tillägg/)).toBeTruthy();
    expect(screen.getByRole("radio", { name: /Nämnden/, checked: true })).toBeTruthy();
    expect(answer().value).toBe(note);
    expect(screen.getByDisplayValue("Eget utkast")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Rensa val" }));
    fireEvent.change(answer(), { target: { value: "" } });
    expect(screen.queryByText(/Ditt svar finns kvar/)).toBeNull();

    // Restoring the original answer still retries in Ask. An edit is a new send.
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.change(answer(), { target: { value: note } });
    view.rerender(<Harness initialMessages={askedForRecipient} flowDraftEditingAllowed />);
    spies.mode = "fail";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await screen.findByRole("radio", { name: /Nämnden/, checked: true });
    expect(answer().value).toBe(note);
    spies.mode = "answer";
    fireEvent.click(screen.getByRole("radio", { name: /Ledningen/ }));
    fireEvent.change(answer(), { target: { value: "Kort" } });
    fireEvent.keyDown(answer(), { key: "Enter" });
    await screen.findByText("Gränsen är 700 000 kr.");
    const original = {
      text: `Nämnden\n\n${note.trim()}`,
      body: { files: [], flow_draft_editing_allowed: false }
    };
    expect(spies.sent).toMatchObject([
      original,
      original,
      { text: "Ledningen\n\nKort", body: { files: [], flow_draft_editing_allowed: true } }
    ]);
    expect(screen.getByDisplayValue("Eget utkast")).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.queryByRole("button", { name: "Försök igen" })).toBeNull();
  });

  it.each(["answer", "fail"] as const)(
    "keeps the draft and file separate from a card answer and its retry (%s)",
    async (mode) => {
      spies.mode = mode;
      spies.overLimit = mode === "fail";
      const { appContext } = setupPdfUpload();
      const { container } = renderInApp(<Harness initialMessages={askedForRecipient} />, {
        appContext
      });
      const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
      const file = new File(["%PDF"], "Policy.pdf", { type: "application/pdf" });
      const field = screen.getByRole("textbox", { name: /^Fråga / });
      fireEvent.change(field, { target: { value: "En ny fråga" } });
      fireEvent.change(input, { target: { files: [file] } });
      const attachments = await screen.findByRole("list", { name: "1 bilaga bifogad" });
      await waitFor(() => expect(within(attachments).queryByText("Laddar upp…")).toBeNull());
      if (mode === "fail") {
        await screen.findByText(/beräknas ta mer plats än modellen har kvar/);
        fireEvent.change(screen.getByRole("textbox", { name: "Eget svar eller tillägg" }), {
          target: { value: "Ett tillägg" }
        });
      }
      fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
      fireEvent.click(screen.getByRole("button", { name: "Svara" }));
      if (mode === "fail") {
        await screen.findByRole("button", { name: "Försök igen" });
        expect(screen.getByDisplayValue("En ny fråga")).toBeTruthy();
        expect(screen.getByDisplayValue("Ett tillägg")).toBeTruthy();
        expect(screen.getByRole("radio", { name: /Nämnden/, checked: true })).toBeTruthy();
        expect(screen.getByRole("button", { name: "Ta bort Policy.pdf" })).toBeTruthy();
        spies.mode = "answer";
        const card = screen.getByRole("region", { name: "Vem ska läsa PM:et?" });
        fireEvent.click(within(card).getByRole("button", { name: "Försök igen" }));
      }
      await screen.findByText("Gränsen är 700 000 kr.");
      expect(spies.sent).toHaveLength(mode === "fail" ? 2 : 1);
      for (const sent of spies.sent)
        expect(sent).toMatchObject({
          text: mode === "fail" ? "Nämnden\n\nEtt tillägg" : "Nämnden",
          body: { files: [] }
        });
      expect(screen.getByDisplayValue("En ny fråga")).toBe(document.activeElement);
      expect(screen.getByRole("button", { name: "Ta bort Policy.pdf" })).toBeTruthy();
    }
  );
});

describe("ChatView streaming an answer", () => {
  it("says that an answer is coming when the request goes, not while it waits for a model save", async () => {
    spies.mode = "hold";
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

      // The settings save precedes dispatch and the assistant response.
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 50));
      });
      expect(spies.sent).toHaveLength(0);
      expect(screen.getByText("Sparar chattinställningar…")).toBeTruthy();
      expect(screen.queryByText("Assistenten tänker…")).toBeNull();
      expect(spies.announce).toHaveBeenCalledWith("Sparar chattinställningar…");
      expect(spies.announce).not.toHaveBeenCalledWith("Assistenten skriver ett svar");
      expect(wouldWarn()).toBe(true);

      await act(async () => {
        release();
        await save;
      });
      await waitFor(() => expect(spies.sent).toHaveLength(1));
      expect(
        spies.announce.mock.calls.filter(([text]) => text === "Assistenten skriver ett svar")
      ).toHaveLength(1);
      // The question has left even though the answer is still streaming.
      const stop = await screen.findByRole("button", { name: "Stoppa generering" });
      expect(wouldWarn()).toBe(false);
      fireEvent.click(stop);
      await screen.findByRole("button", { name: "Skicka meddelande" });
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
    // In a conversation the composer stays mounted when a question is sent, so only the
    // choice's own place in the save queue can hold the question.
    const earlier: EneoUIMessage[] = [
      { id: "q0", role: "user", parts: [{ type: "text", text: "Hej" }] },
      { id: "a0", role: "assistant", parts: [{ type: "text", text: "Hej!", state: "done" }] }
    ];
    try {
      renderInApp(
        <Harness
          initialMessages={earlier}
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
    expect(wouldWarn()).toBe(false);
  });

  it("tells the page about each tool call that finished and about the finished answer", async () => {
    spies.mode = "tool";
    const onToolCallFinished = vi.fn();
    const onAnswerFinished = vi.fn();
    renderInApp(
      <Harness onToolCallFinished={onToolCallFinished} onAnswerFinished={onAnswerFinished} />
    );
    ask("Flytta steget först");

    await waitFor(() => expect(onAnswerFinished).toHaveBeenCalledTimes(1));
    expect(onToolCallFinished).toHaveBeenCalledTimes(1);
    expect(onToolCallFinished.mock.calls[0]?.[0]).toMatchObject({
      toolCallId: "call-1",
      toolName: "move_step",
      state: "output-available"
    });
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
  it("sends a fresh upload when a picked file matches a previous attachment's metadata", async () => {
    spies.mode = "answer";
    const earlier = {
      id: "earlier",
      name: "Policy.pdf",
      mimetype: "application/pdf",
      size: 2,
      original_size: 5
    };
    const { appContext } = setupPdfUpload(1_000);
    const { container } = renderInApp(
      <Harness
        conversation={{ key: "session-1" }}
        initialMessages={[
          {
            id: "q",
            role: "user",
            parts: [{ type: "text", text: "Läs policyn" }],
            metadata: { files: [earlier] }
          },
          { id: "a", role: "assistant", parts: [{ type: "text", text: "Klart" }] }
        ]}
      />,
      { appContext }
    );
    const edited = new File(["%PDF2"], earlier.name, { type: earlier.mimetype });
    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [edited] }
    });
    await screen.findByRole("button", { name: "Ta bort Policy.pdf" });
    ask("Läs den nya versionen");
    await waitFor(() => expect(spies.sent).toHaveLength(1));
    expect(spies.sent[0]?.body).toMatchObject({ files: [{ id: "file-1" }] });
  });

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

  it.each(["cancel", "send"])(
    "keeps a separate draft's mention after a queued retry (%s)",
    async (action) => {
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
      ask("Beskriv avtalet");
      const retry = await screen.findByRole("button", { name: "Försök igen" });
      fireEvent.change(screen.getByRole("textbox", { name: /^Fråga / }), {
        target: { value: "Granska villkoren" }
      });
      fireEvent.click(screen.getByRole("combobox", { name: "Nämn" }));
      fireEvent.click(await screen.findByRole("option", { name: "@juristen" }));
      const gate = Promise.withResolvers<void>();
      const change = queuePartnerUpdate(() => gate.promise);
      try {
        fireEvent.click(retry);
        const cancel = await screen.findByRole("button", { name: "Avbryt nytt försök" });
        if (action === "cancel") fireEvent.click(cancel);
      } finally {
        await act(async () => {
          gate.resolve();
          await change;
          await awaitPartnerUpdates();
        });
      }
      if (action === "send") {
        await waitFor(() => expect(spies.sent).toHaveLength(2));
        await screen.findByRole("button", { name: "Försök igen" });
        expect(spies.sent[1]).toMatchObject({ text: "Beskriv avtalet", body: { tools: null } });
      }
      spies.mode = "answer";
      fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
      await screen.findByText("Gränsen är 700 000 kr.");
      expect(spies.sent).toHaveLength(action === "send" ? 3 : 2);
      expect(spies.sent.at(-1)).toMatchObject({
        text: "Granska villkoren",
        body: { tools: { assistants: [{ id: "assistant-9" }] } }
      });
    }
  );

  it.each(["send", "stop"])("retains a saved group recipient on retry (%s)", async (action) => {
    const member = { id: "assistant-9", handle: "juristen" };
    const tools = { assistants: [member] };
    const initialMessages = mapSessionMessages([
      {
        id: "m1",
        question: "Granska avtalet",
        answer: "",
        files: [],
        generated_files: [],
        references: [],
        tools
      }
    ]);
    renderInApp(
      <Harness
        initialMessages={initialMessages}
        chatPartner={{
          type: "group-chat",
          id: "group-1",
          name: "Upphandlingsgruppen",
          mentionableAssistants: [member, { id: "assistant-8", handle: "handläggaren" }]
        }}
      />
    );
    spies.mode = "answer";
    const recipient = () => screen.getByRole("combobox", { name: "Nämn" });
    if (action === "send") {
      fireEvent.click(recipient());
      fireEvent.click(await screen.findByRole("option", { name: "@handläggaren" }));
      fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
      await screen.findByText("Gränsen är 700 000 kr.");
      expect(recipient().textContent).toContain("@handläggaren");
    } else {
      const gate = Promise.withResolvers<void>();
      const change = queuePartnerUpdate(() => gate.promise);
      try {
        fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
        fireEvent.click(await screen.findByRole("button", { name: "Stoppa och ändra" }));
        expect(spies.sent).toHaveLength(0);
        expect(recipient().textContent).toContain("@juristen");
      } finally {
        await act(async () => {
          gate.resolve();
          await change;
          await awaitPartnerUpdates();
        });
      }
      fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
      await screen.findByText("Gränsen är 700 000 kr.");
    }
    expect(spies.sent).toMatchObject([{ text: "Granska avtalet", body: { tools } }]);
  });

  it("stops an answer from the stop button and says so", async () => {
    spies.mode = "hold";
    renderInApp(<Harness footerActions={(sending) => <button disabled={sending}>Läge</button>} />);
    const mode = () => screen.getByRole("button", { name: "Läge" }).hasAttribute("disabled");
    expect(mode()).toBe(false);
    ask("Vilken gräns gäller?");
    const stop = await screen.findByRole("button", { name: "Stoppa generering" });
    expect(mode()).toBe(true);
    fireEvent.click(stop);
    await waitFor(() => expect(mode()).toBe(false));
    await waitFor(() => expect(spies.announce).toHaveBeenCalledWith("Svaret stoppades"));
    expect(spies.announce).not.toHaveBeenCalledWith("Svaret är klart");
    expect(await screen.findByRole("button", { name: "Skicka meddelande" })).toBeTruthy();
  });
});

describe("ChatView docked composer", () => {
  it("restores lost focus when a replacement conversation already has messages", async () => {
    renderInApp(<Harness initialMessages={askedForRecipient} focusComposerIfLost />);
    const composer = screen.getByRole("textbox", { name: /^Fråga / });
    await waitFor(() => expect(document.activeElement === composer).toBe(true));
  });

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

  it("explains an offline retry and waits for an explicit retry after reconnecting", async () => {
    spies.mode = "provider";
    renderInApp(<Harness flowDraftEditingAllowed={false} />);
    ask("Beskriv steg ett");
    await screen.findByRole("button", { name: "Försök igen" });

    act(() => void window.dispatchEvent(new Event("offline")));
    const retry = screen.getByRole("button", { name: "Försök igen", description: /offline/ });
    expect(retry.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(retry);
    expect(spies.sent).toHaveLength(1);

    spies.mode = "answer";
    act(() => void window.dispatchEvent(new Event("online")));
    expect(spies.sent).toHaveLength(1);
    expect(retry.getAttribute("aria-disabled")).not.toBe("true");
    fireEvent.click(retry);
    await waitFor(() => expect(spies.sent).toHaveLength(2));
    expect(spies.sent[1]?.text).toBe("Beskriv steg ett");
  });

  it("keeps a card answer editable offline and waits for Enter after reconnecting", async () => {
    renderInApp(<Harness initialMessages={askedForRecipient} />);
    act(() => void window.dispatchEvent(new Event("offline")));
    const field = screen.getByRole("textbox", { name: "Eget svar eller tillägg" });
    fireEvent.change(field, { target: { value: "Nämnden" } });
    const reply = screen.getByRole("button", { name: "Svara", description: /offline/ });
    expect(reply.getAttribute("aria-disabled")).toBe("true");
    fireEvent.keyDown(field, { key: "Enter" });
    act(() => void window.dispatchEvent(new Event("online")));
    expect(spies.sent).toHaveLength(0);
    expect(reply.getAttribute("aria-disabled")).not.toBe("true");
    fireEvent.keyDown(field, { key: "Enter" });
    await waitFor(() => expect(spies.sent).toHaveLength(1));
    expect(spies.sent[0]?.text).toBe("Nämnden");
  });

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
      const { appContext } = setupPdfUpload();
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
    }
  );
});

describe("ChatView when generation fails", () => {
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
    expect(region.contains(screen.getByRole("list", { name: "Tekniska detaljer" }))).toBe(true);
    expect(screen.getByRole("button", { name: "Dölj detaljer" })).toBe(details);
    fireEvent.click(details);
    expect(details.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("list", { name: "Tekniska detaljer" })).toBeNull();
    // The failed first question returns to the composer instead of vanishing.
    await waitFor(() =>
      expect((screen.getByRole("textbox", { name: /^Fråga / }) as HTMLTextAreaElement).value).toBe(
        "Vilken gräns gäller?"
      )
    );

    spies.mode = "answer";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / }).value).toBe("");
    expect(spies.sent.map((call) => call.text)).toEqual([
      "Vilken gräns gäller?",
      "Vilken gräns gäller?"
    ]);
  });

  it("puts the question's attachments back in the composer, previews intact", async () => {
    const { appContext, revoke } = setupPdfUpload();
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
  });

  it.each(["original", "new"] as const)(
    "retracts a retry only when the removed file belongs to it (%s)",
    async (removed) => {
      const { appContext } = setupPdfUpload();
      const { container } = renderInApp(<Harness />, { appContext });
      const attach = async (id: string, name: string) => {
        spies.holdUpload = () => {};
        fireEvent.change(container.querySelector('input[type="file"]')!, {
          target: { files: [new File(["%PDF"], name, { type: "application/pdf" })] }
        });
        await act(async () => spies.holdUpload!({ id, name }));
      };
      await attach("a", "Policy.pdf");
      ask("Sammanfatta policyn");
      const retry = await screen.findByRole("button", { name: "Försök igen" });
      await attach("b", "Brev.pdf");
      const field = screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / });
      fireEvent.change(field, { target: { value: "Granska brevet" } });
      const original = removed === "original";
      const file = original ? "Policy.pdf" : "Brev.pdf";
      fireEvent.click(screen.getByRole("button", { name: `Ta bort ${file}` }));
      expect(field.value).toBe("Granska brevet");
      expect(retry.isConnected).toBe(!original);
      spies.mode = "answer";
      fireEvent.click(original ? screen.getByRole("button", { name: "Skicka meddelande" }) : retry);
      await screen.findByText("Gränsen är 700 000 kr.");
      expect(spies.sent[1]).toMatchObject({
        text: original ? "Granska brevet" : "Sammanfatta policyn",
        body: { files: [{ id: original ? "b" : "a" }] }
      });
    }
  );

  it("keeps a rejected question separate from an attachment added while waiting", async () => {
    spies.mode = "late-context";
    const { appContext } = setupPdfUpload();
    const view = renderInApp(<Harness />, { appContext });
    ask("Visa stegen");
    await waitFor(() => expect(spies.contextStream).not.toBeNull());
    fireEvent.change(view.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
    });
    await waitFor(() => expect(screen.queryByText("Laddar upp…")).toBeNull());
    await rejectAfterSession();
    expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / }).value).toBe("");
    expect(screen.getByRole("button", { name: "Ta bort Policy.pdf" })).toBeTruthy();
    spies.mode = "answer";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent[1]?.body).toMatchObject({ files: [] });
    expect(screen.getByRole("button", { name: "Ta bort Policy.pdf" })).toBeTruthy();
  });

  it("restores late-rejected text without reclaiming or reuploading accepted files", async () => {
    const deleteCount = vi.mocked(browserApi.DELETE).mock.calls.length;
    const uploadCount = () =>
      vi.mocked(browserApi.POST).mock.calls.filter((call) => call[0] === "/api/v1/files/").length;
    const uploadsBefore = uploadCount();
    spies.mode = "late-context";
    const { appContext } = setupPdfUpload(1_000_000);
    const view = renderInApp(<Harness />, { appContext });
    fireEvent.change(view.container.querySelector('input[type="file"]')!, {
      target: {
        files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })]
      }
    });
    await waitFor(() => expect(screen.queryByText("Laddar upp…")).toBeNull());
    ask("Sammanfatta policyn");
    await rejectAfterSession();
    expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / }).value).toBe(
      "Sammanfatta policyn"
    );
    expect(screen.queryByRole("button", { name: "Ta bort Policy.pdf" })).toBeNull();
    expect(screen.queryByText(/Ditt utkast har bevarats/)).toBeNull();
    const retry = screen.getByRole("button", {
      name: "Försök igen",
      description: /1 bilaga.*bifoga.*igen/
    });
    spies.mode = "fail";
    fireEvent.click(retry);
    await screen.findByText("Något gick fel. Försök igen.");
    expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / }).value).toBe("");
    spies.mode = "answer";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await waitFor(() => expect(spies.sent).toHaveLength(3));
    expect(spies.sent.map(({ body }) => body)).toMatchObject(
      Array(3).fill({ files: [{ id: "file-1" }] })
    );
    expect(uploadCount()).toBe(uploadsBefore + 1);
    view.unmount();
    expect(vi.mocked(browserApi.DELETE).mock.calls.length).toBe(deleteCount);
  });

  it("keeps an upload and draft through a session restart without replaying the old answer", async () => {
    spies.mode = "answer";
    spies.holdUpload = () => {};
    const { appContext } = setupPdfUpload();
    const work = vi.fn();
    const view = renderInApp(
      <Harness
        conversation={{ key: "old" }}
        onWorkChange={work}
        initialMessages={askedForRecipient}
      />,
      { appContext }
    );
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.change(screen.getByRole("textbox", { name: /^Fråga / }), {
      target: { value: "Läs underlaget" }
    });
    fireEvent.change(view.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
    });
    await screen.findByRole("list", { name: "1 bilaga bifogad" });
    expect(work).toHaveBeenLastCalledWith(true);
    view.rerender(
      <Harness conversation={{ key: "new", fallback: <p>Laddar</p> }} onWorkChange={work} />
    );
    expect(screen.getByText("Laddar")).toBeTruthy();
    expect(work).not.toHaveBeenCalledWith(false);
    await act(async () => spies.holdUpload!({ id: "file-1", name: "Policy.pdf" }));
    view.rerender(<Harness conversation={{ key: "new" }} onWorkChange={work} />);
    expect(work).not.toHaveBeenCalledWith(false);
    expect(screen.queryByRole("radio", { name: /Nämnden/ })).toBeNull();
    expect(screen.getByDisplayValue("Läs underlaget")).toBeTruthy();
    expect(spies.sent).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
    await waitFor(() => expect(spies.sent).toHaveLength(1));
    expect(spies.sent[0]?.text).toBe("Läs underlaget");
    expect(spies.sent[0]?.body).toMatchObject({ session_id: "new", files: [{ id: "file-1" }] });
    await waitFor(() => expect(spies.announce).toHaveBeenCalledWith("Svaret är klart"));
    expect(work).toHaveBeenLastCalledWith(false);
  });

  it("sends a question with uploads still running and issues the request once they are done", async () => {
    spies.mode = "answer";
    spies.holdUpload = () => {};
    const { appContext } = setupPdfUpload();
    const { container } = renderInApp(<Harness />, { appContext });
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    fireEvent.change(input, {
      target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
    });
    await screen.findByRole("list", { name: "1 bilaga bifogad" });

    ask("Sammanfatta policyn");
    // The question is in the conversation at once, with its upload on it,
    // while nothing has been sent and the composer is clear.
    const question = await screen.findByText("Sammanfatta policyn");
    expect(question).toBeTruthy();
    expect(screen.getByText("Laddar upp bilagor (0 av 1)...")).toBeTruthy();
    expect(spies.sent).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "Ta bort Policy.pdf" })).toBeNull();
    expect(screen.getByRole("button", { name: "Stoppa och ändra" })).toBeTruthy();

    await act(async () => {
      spies.holdUpload!({ id: "file-1", name: "Policy.pdf" });
    });
    await waitFor(() => expect(spies.sent).toHaveLength(1));
    expect(spies.sent[0]?.body).toMatchObject({ files: [{ id: "file-1" }] });
    expect(await screen.findByText("Gränsen är 700 000 kr.")).toBeTruthy();
    expect(screen.queryByText(/Laddar upp bilagor/)).toBeNull();
  });

  async function resendWithdrawnAskInEdit(rerender: ReturnType<typeof renderInApp>["rerender"]) {
    rerender(<Harness flowDraftEditingAllowed />);
    spies.mode = "answer";
    fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
    await waitFor(() =>
      expect(spies.sent[0]).toMatchObject({
        text: "Sammanfatta policyn",
        body: { flow_draft_editing_allowed: false, files: [{ id: "file-1" }] }
      })
    );
  }

  it.each(["stop", "hold", "changed"])("restores a pending upload (%s)", async (reason) => {
    spies.holdUpload = () => {};
    const { appContext } = setupPdfUpload();
    let hold: string | undefined;
    const { container, rerender } = renderInApp(
      <Harness flowDraftEditingAllowed={false} recheckSend={() => hold} />,
      {
        appContext
      }
    );
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    fireEvent.change(input, {
      target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
    });
    await screen.findByRole("list", { name: "1 bilaga bifogad" });

    ask("Sammanfatta policyn");
    await screen.findByText("Laddar upp bilagor (0 av 1)...");
    expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / }).readOnly).toBe(
      true
    );
    expect(container.querySelector<HTMLInputElement>('input[type="file"]')?.disabled).toBe(true);
    if (reason === "stop") {
      fireEvent.click(screen.getByRole("button", { name: "Stoppa och ändra" }));
    } else if (reason === "changed") {
      await act(async () => {
        hold = "Kontrollera läget igen.";
        spies.holdUpload!({ id: "file-1", name: "Policy.pdf" });
      });
      expect(spies.sent).toHaveLength(0);
    } else {
      rerender(<Harness sendUnavailable="Kontrollera läget igen." />);
    }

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
    if (reason === "stop") await resendWithdrawnAskInEdit(rerender);
  });

  it.each(["stop", "hold"])("undoes a queued send (%s)", async (reason) => {
    spies.mode = "answer";
    let release!: () => void;
    const save = queuePartnerUpdate(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        })
    );
    try {
      const { appContext, revoke } = setupPdfUpload();
      const { container, rerender } = renderInApp(<Harness flowDraftEditingAllowed={false} />, {
        appContext
      });
      const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
      fireEvent.change(input, {
        target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
      });
      const attachments = await screen.findByRole("list", { name: "1 bilaga bifogad" });
      await waitFor(() => expect(within(attachments).queryByText("Laddar upp…")).toBeNull());

      ask("Sammanfatta policyn");
      // Waiting behind the save, the question has taken its attachment along.
      expect(screen.queryByRole("button", { name: "Ta bort Policy.pdf" })).toBeNull();
      if (reason === "stop") {
        fireEvent.click(screen.getByRole("button", { name: "Stoppa och ändra" }));
      } else {
        rerender(<Harness sendUnavailable="Kontrollera läget igen." />);
      }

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
      if (reason === "stop") await resendWithdrawnAskInEdit(rerender);
    } finally {
      // The save queue is module state: never leave it waiting for the next test.
      release();
      await save;
    }
  });

  it("keeps a first question in the conversation, and the focus in its composer, from its uploads through a model save", async () => {
    spies.mode = "answer";
    spies.holdUpload = () => {};
    let release!: () => void;
    const saving = new Promise<void>((resolve) => (release = resolve));
    let save = Promise.resolve();
    try {
      const { appContext } = setupPdfUpload();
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
    }
  });

  it("sends nothing, and lets its attachment go, when the view goes while the question waits for a model save", async () => {
    spies.mode = "answer";
    let release!: () => void;
    const saving = new Promise<void>((resolve) => (release = resolve));
    const save = queuePartnerUpdate(() => saving);
    try {
      const { appContext, revoke } = setupPdfUpload();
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
      expect(revoke).toHaveBeenCalledWith("blob:policy");

      // Finishing the save cannot send the question or release the file twice.
      await act(async () => {
        release();
        await save;
      });
      expect(spies.sent).toHaveLength(0);
      expect(revoke).toHaveBeenCalledTimes(1);
      expect(vi.mocked(browserApi.DELETE).mock.calls.slice(deletes)).toEqual([
        ["/api/v1/files/{id}/", { params: { path: { id: "file-1" } } }]
      ]);
    } finally {
      // The save queue is module state: never leave it waiting for the next test.
      release();
      await save;
    }
  });
});

describe("flow message editing across mode changes", () => {
  it.each(["before", "during"])(
    "keeps a second rejection in Ask when switching to Edit %s the retry",
    async (when) => {
      spies.mode = "late-context";
      const view = renderInApp(<Harness flowDraftEditingAllowed={false} />);
      ask("Visa stegen");
      await rejectAfterSession();
      const composer = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / });
      expect(composer().value).toBe("Visa stegen");

      if (when === "before") view.rerender(<Harness flowDraftEditingAllowed />);
      spies.contextStream = null;
      fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
      await waitFor(() => expect(spies.contextStream).not.toBeNull());
      if (when === "during") view.rerender(<Harness flowDraftEditingAllowed />);
      await rejectAfterSession();
      expect(composer().value).toBe("");
      const request = { text: "Visa stegen", body: { flow_draft_editing_allowed: false } };
      expect(spies.sent).toMatchObject([request, request]);
      expect(screen.getByRole("button", { name: "Försök igen" })).toBeTruthy();
    }
  );

  it.each(["retry", "new message", "discard"] as const)(
    "keeps temporary Ask files with the failed retry in Edit (%s)",
    async (action) => {
      spies.mode = "fail";
      const { appContext, revoke } = setupPdfUpload();
      const view = renderInApp(<Harness flowDraftEditingAllowed={false} />, { appContext });
      fireEvent.change(view.container.querySelector('input[type="file"]')!, {
        target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
      });
      await waitFor(() => expect(screen.queryByText("Laddar upp…")).toBeNull());
      ask("Sammanfatta policyn");
      const retry = () => screen.getByRole("button", { name: "Försök igen" });
      await screen.findByRole("button", { name: "Ta bort Policy.pdf" });
      view.rerender(<Harness flowDraftEditingAllowed />);
      fireEvent.click(retry());
      await waitFor(() => expect(spies.sent).toHaveLength(2));
      await screen.findByText("Något gick fel. Försök igen.");
      expect(screen.queryByRole("button", { name: "Ta bort Policy.pdf" })).toBeNull();
      expect(
        screen.getByRole("button", {
          name: "Försök igen",
          description: /1 bilaga i läget Fråga.*tas bort/
        })
      ).toBe(retry());
      expect(revoke).not.toHaveBeenCalled();
      const deletes = vi.mocked(browserApi.DELETE).mock.calls.length;

      if (action === "discard") {
        const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / });
        fireEvent.change(input, { target: { value: "Eget utkast" } });
        fireEvent.click(screen.getByRole("button", { name: "Visa detaljer" }));
        expect(screen.getByText("Policy.pdf")).toBeTruthy();
        fireEvent.click(screen.getByRole("button", { name: "Ta bort försöket och bilagorna" }));
        expect(input.value).toBe("Eget utkast");
        expect(document.activeElement).toBe(input);
        expect(screen.queryByRole("button", { name: "Försök igen" })).toBeNull();
        expect(spies.sent).toHaveLength(2);
        expect(vi.mocked(browserApi.DELETE).mock.calls.length - deletes).toBe(1);
        expect(revoke).toHaveBeenCalledWith("blob:policy");
        return;
      }

      spies.mode = "answer";
      if (action === "retry") fireEvent.click(retry());
      else ask("Lägg till ett steg");
      await screen.findByText("Gränsen är 700 000 kr.");
      const original = { flow_draft_editing_allowed: false, files: [{ id: "file-1" }] };
      expect(spies.sent.map(({ body }) => body)).toMatchObject([
        original,
        original,
        action === "retry" ? original : { flow_draft_editing_allowed: true, files: [] }
      ]);
      expect(revoke).toHaveBeenCalledWith("blob:policy");
      expect(vi.mocked(browserApi.DELETE).mock.calls.length - deletes).toBe(
        action === "retry" ? 0 : 1
      );
    }
  );

  it("retries a recovered card in its own mode after a separate message is rejected", async () => {
    spies.mode = "late-context";
    const props = {
      initialMessages: askedForRecipient,
      answerContext: { hint: "Fråga", readOnly: false }
    };
    const view = renderInApp(<Harness {...props} flowDraftEditingAllowed={false} />);
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    await rejectAfterSession();

    view.rerender(<Harness {...props} flowDraftEditingAllowed />);
    spies.contextStream = null;
    ask("En annan fråga");
    fireEvent.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Skicka utan mitt svar"
      })
    );
    await rejectAfterSession();

    // Each retry must repeat its own message, with its own permission.
    const log = within(screen.getByRole("log", { name: "Konversation" }));
    expect(log.getByRole("button", { name: "Försök igen" })).toBeTruthy();
    const card = within(screen.getByRole("region", { name: "Vem ska läsa PM:et?" }));
    spies.mode = "answer";
    fireEvent.click(
      card.getByRole("button", { name: "Försök igen", description: /ändrar inte flödet/ })
    );
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent).toMatchObject([
      { text: "Nämnden", body: { flow_draft_editing_allowed: false } },
      { text: "En annan fråga", body: { flow_draft_editing_allowed: true } },
      { text: "Nämnden", body: { flow_draft_editing_allowed: false, files: [] } }
    ]);
    expect(screen.getByDisplayValue("En annan fråga")).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it.each(["card", "message"])(
    "can confirm a previous %s retry when the separate draft is too large",
    async (source) => {
      spies.mode = "broken-after-card";
      renderInApp(
        <Harness
          initialMessages={source === "card" ? askedForRecipient : undefined}
          answerContext={{ hint: "Fråga", readOnly: false }}
          flowDraftEditingAllowed={false}
        />
      );
      if (source === "card") {
        fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
        fireEvent.click(screen.getByRole("button", { name: "Svara" }));
      } else {
        ask("Beskriv flödet");
      }
      await screen.findByRole("radio", { name: /Nämnden/, checked: false });
      fireEvent.click(screen.getByRole("radio", { name: /Ledningen/ }));
      spies.overLimit = true;
      fireEvent.change(screen.getByRole("textbox", { name: /^Fråga / }), {
        target: { value: "Ett för stort utkast" }
      });
      const estimate = /beräknas ta mer plats än modellen har kvar/;
      if (source === "card") await screen.findByText(estimate);
      expect(screen.getByRole("radio", { name: /Ledningen/, checked: true })).toBeTruthy();
      spies.mode = "answer";
      const log = within(screen.getByRole("log", { name: "Konversation" }));
      fireEvent.click(log.getByRole("button", { name: "Försök igen" }));
      expect(spies.sent).toHaveLength(1);
      const dialog = within(await screen.findByRole("alertdialog"));
      if (source === "message") await screen.findByText(estimate);
      fireEvent.click(dialog.getByRole("button", { name: "Skicka utan mitt svar" }));
      await waitFor(() => expect(spies.sent).toHaveLength(2));
      expect(spies.sent[1]).toMatchObject({
        text: source === "card" ? "Nämnden" : "Beskriv flödet",
        body: { flow_draft_editing_allowed: false, files: [] }
      });
      expect(screen.getByDisplayValue("Ett för stort utkast")).toBeTruthy();
    }
  );

  it("uses the current mode for an identical answer on a new card", async () => {
    spies.mode = "new-card";
    const view = renderInApp(
      <Harness initialMessages={askedForRecipient} flowDraftEditingAllowed={false} />
    );
    const pick = () => fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    const answer = () => fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    pick();
    answer();
    await screen.findByText("Gränsen är 700 000 kr.");
    await screen.findByRole("radio", { name: /Nämnden/, checked: false });
    view.rerender(<Harness initialMessages={askedForRecipient} flowDraftEditingAllowed />);
    spies.mode = "answer";
    pick();
    answer();
    await waitFor(() => expect(spies.sent).toHaveLength(2));
    expect(spies.sent).toMatchObject([
      { text: "Nämnden", body: { flow_draft_editing_allowed: false } },
      { text: "Nämnden", body: { flow_draft_editing_allowed: true } }
    ]);
  });

  it("keeps the original card identity if a stream breaks after the next question", async () => {
    spies.mode = "broken-after-card";
    const view = renderInApp(
      <Harness initialMessages={askedForRecipient} flowDraftEditingAllowed={false} />
    );
    const pick = () => fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    pick();
    fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    await screen.findByRole("button", { name: "Försök igen" });
    view.rerender(<Harness initialMessages={askedForRecipient} flowDraftEditingAllowed />);
    pick();
    spies.mode = "fail";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await waitFor(() => expect(spies.sent).toHaveLength(2));
    spies.mode = "answer";
    fireEvent.click(await screen.findByRole("button", { name: "Svara" }));
    await waitFor(() => expect(spies.sent).toHaveLength(3));
    expect(spies.sent.map(({ body }) => body)).toMatchObject([
      { flow_draft_editing_allowed: false },
      { flow_draft_editing_allowed: false },
      { flow_draft_editing_allowed: true }
    ]);
  });

  const tools: ChatPartner = {
    ...partner,
    enabledCapabilities: ["charts"],
    availableCapabilities: [{ purpose: "charts", available: true, reason: null }],
    mcpServers: [
      {
        id: "diarium",
        name: "Diarium",
        purpose: "general",
        is_enabled: true,
        description: null,
        http_url: null,
        http_auth_type: null,
        tags: null,
        readiness_reason: null,
        icon_url: null,
        security_classification: null,
        tools: []
      }
    ]
  };

  it("keeps a disabled server when another tool changes during its absence", async () => {
    spies.mode = "answer";
    const chat = (chatPartner: ChatPartner, key = "session-1") => (
      <Harness chatPartner={chatPartner} conversation={{ key }} flowDraftEditingAllowed={false} />
    );
    const view = renderInApp(chat(tools), {
      appContext: testAppContext({ permissions: ["charts"] })
    });
    const toggle = async (name: string) => {
      const button = screen.getByRole("button", { name: /Verktyg:/ });
      fireEvent.click(button);
      fireEvent.click(await screen.findByRole("switch", { name }));
      fireEvent.click(button);
    };

    await toggle("Diarium");
    view.rerender(chat({ ...tools, mcpServers: [] }));
    await toggle("Diagram");
    view.rerender(chat(tools));
    ask("Beskriv flödet");
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent[0]?.body).toMatchObject({
      disabled_capabilities: ["charts"],
      disabled_mcp_server_ids: ["diarium"]
    });

    // Re-enable the server while the capability is hidden.
    view.rerender(chat({ ...tools, enabledCapabilities: [] }));
    await toggle("Diarium");
    view.rerender(chat(tools));
    ask("Förklara mer");
    await waitFor(() => expect(spies.sent).toHaveLength(2));
    expect(spies.sent[1]?.body).toMatchObject({
      disabled_capabilities: ["charts"],
      disabled_mcp_server_ids: undefined
    });

    view.rerender(chat(tools, "session-2"));
    expect(screen.getByRole("button", { name: /Verktyg: 3 av 3/ })).toBeTruthy();
  });

  it("turns off sketches, capabilities and servers together in the outgoing request", async () => {
    spies.mode = "answer";
    renderInApp(<Harness chatPartner={tools} flowDraftEditingAllowed={false} />, {
      appContext: testAppContext({ permissions: ["charts"] })
    });
    fireEvent.click(screen.getByRole("button", { name: /Verktyg: 3 av 3/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Alla av" }));
    fireEvent.click(screen.getByRole("button", { name: /Verktyg: 0 av 3/ }));
    ask("Beskriv flödet");
    await waitFor(() => expect(spies.sent).toHaveLength(1));
    expect(spies.sent[0]?.body).toMatchObject({
      flow_sketch_enabled: false,
      disabled_capabilities: ["charts"],
      disabled_mcp_server_ids: ["diarium"]
    });
  });

  it("uses the flow tool switch without changing the question or enabling edits on retry", async () => {
    renderInApp(<Harness flowDraftEditingAllowed={false} />);
    ask("Skissa på ett förslag");
    await screen.findByRole("button", { name: "Försök igen" });
    fireEvent.click(screen.getByRole("button", { name: /Verktyg: 1 av 1/ }));
    fireEvent.click(await screen.findByRole("switch", { name: "Flödesskisser" }));
    fireEvent.click(screen.getByRole("button", { name: /Verktyg: 0 av 1/ }));
    spies.mode = "answer";
    fireEvent.click(await screen.findByRole("button", { name: "Försök igen" }));
    await waitFor(() => expect(spies.sent).toHaveLength(2));
    expect(spies.sent).toMatchObject([
      {
        text: "Skissa på ett förslag",
        body: { flow_sketch_enabled: true, flow_draft_editing_allowed: false }
      },
      {
        text: "Skissa på ett förslag",
        body: { flow_sketch_enabled: false, flow_draft_editing_allowed: false }
      }
    ]);
  });

  it.each(["interrupted", "completed"])(
    "keeps a recovered answer only while a separate send has failed (%s)",
    async (outcome) => {
      spies.mode = "late-context";
      renderInApp(<Harness initialMessages={askedForRecipient} flowDraftEditingAllowed={false} />);
      const answer = screen.getByRole("textbox", { name: "Eget svar eller tillägg" });
      fireEvent.change(answer, { target: { value: "Eget svar till nämnden" } });
      fireEvent.keyDown(answer, { key: "Enter" });
      await rejectAfterSession();
      spies.contextStream = null;
      if (outcome === "completed") spies.mode = "answer";
      ask("En annan fråga");
      if (outcome === "completed") {
        await screen.findByText("Gränsen är 700 000 kr.");
        expect(screen.queryByRole("radio")).toBeNull();
      } else {
        await waitFor(() => expect(spies.contextStream).not.toBeNull());
        await act(async () => {
          spies.contextStream!.error(new Error("Anslutningen bröts"));
        });
        expect(await screen.findByDisplayValue("Eget svar till nämnden")).toBeTruthy();
      }
    }
  );

  it("keeps an accepted retry in the log after a later stream interruption", async () => {
    spies.mode = "fail";
    const view = renderInApp(
      <Harness initialMessages={askedForRecipient} flowDraftEditingAllowed={false} />
    );
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    const card = await screen.findByRole("region", { name: "Vem ska läsa PM:et?" });
    await within(card).findByRole("button", { name: "Försök igen" });
    view.rerender(<Harness initialMessages={askedForRecipient} flowDraftEditingAllowed />);
    spies.mode = "late-context";
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await waitFor(() => expect(spies.contextStream).not.toBeNull());
    await act(async () => {
      spies.contextStream!.error(new Error("Anslutningen bröts"));
    });
    const log = within(screen.getByRole("log", { name: "Konversation" }));
    expect(await log.findByRole("button", { name: "Försök igen" })).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(spies.sent.map((item) => item.text)).toEqual(["Nämnden", "Nämnden"]);

    // Stopping while a model change is pending returns to the same retry.
    const gate = Promise.withResolvers<void>();
    const change = queuePartnerUpdate(() => gate.promise);
    try {
      fireEvent.click(log.getByRole("button", { name: "Försök igen" }));
      fireEvent.click(screen.getByRole("button", { name: "Avbryt nytt försök" }));
      expect(document.activeElement).toBe(log.getByRole("button", { name: "Försök igen" }));
    } finally {
      gate.resolve();
      await change;
      await awaitPartnerUpdates();
    }
    expect(spies.sent).toHaveLength(2);

    // A failed retry from history must not reopen an already accepted card.
    spies.mode = "fail";
    fireEvent.click(log.getByRole("button", { name: "Försök igen" }));
    await waitFor(() => expect(spies.sent).toHaveLength(3));
    expect(await log.findByRole("button", { name: "Försök igen" })).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(spies.sent[2]?.body).toMatchObject({ flow_draft_editing_allowed: false });

    spies.mode = "late-context";
    spies.contextStream = null;
    fireEvent.click(log.getByRole("button", { name: "Försök igen" }));
    await rejectAfterSession();
    expect(screen.queryByText(/Ditt utkast har bevarats/)).toBeNull();
    expect(screen.getByText(/Ditt svar finns kvar/)).toBeTruthy();
    expect(screen.getByRole("radio", { name: /Nämnden/, checked: true })).toBeTruthy();
    expect(log.queryByRole("button", { name: "Försök igen" })).toBeNull();
    expect(spies.sent[3]?.body).toMatchObject({ flow_draft_editing_allowed: false });
  });

  it.each([
    { name: "same mode", edit: false, draft: "", after: "Visa stegen", action: "edit" },
    { name: "same text", edit: false, draft: "Visa stegen", after: "Visa stegen", action: "retry" },
    { name: "changed mode", edit: true, draft: "", after: "", action: "retry" },
    {
      name: "same text in Edit",
      edit: true,
      draft: "Visa stegen",
      after: "Visa stegen",
      action: "retry"
    },
    {
      name: "another draft",
      edit: false,
      draft: "Eget utkast",
      after: "Eget utkast",
      action: "retry"
    },
    { name: "accepted file", edit: false, draft: "", after: "", action: "retry", file: true },
    { name: "dispatch", edit: true, draft: "", after: "", action: "send" }
  ])(
    "keeps a queued retry in Ask ($name)",
    async ({ edit, draft, after, action, file: withFile }) => {
      spies.mode = "late-context";
      const { appContext } = setupPdfUpload();
      const view = renderInApp(<Harness flowDraftEditingAllowed={false} />, { appContext });
      if (withFile) {
        fireEvent.change(view.container.querySelector('input[type="file"]')!, {
          target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
        });
        await waitFor(() => expect(screen.queryByText("Laddar upp…")).toBeNull());
      }
      ask("Visa stegen");
      await waitFor(() => expect(spies.contextStream).not.toBeNull());
      await act(async () => {
        spies.contextStream!.error(new Error("Anslutningen bröts"));
      });
      const retry = await screen.findByRole("button", { name: "Försök igen" });
      view.rerender(<Harness flowDraftEditingAllowed={edit} />);
      const composer = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / });
      if (draft) fireEvent.change(composer(), { target: { value: draft } });
      spies.mode = "answer";
      const gate = Promise.withResolvers<void>();
      const change = queuePartnerUpdate(() => gate.promise);
      try {
        fireEvent.click(retry);
        expect(spies.sent).toHaveLength(1);
        if (action !== "send") {
          const label = action === "retry" ? "Avbryt nytt försök" : "Stoppa och ändra";
          fireEvent.click(screen.getByRole("button", { name: label }));
          expect(composer().value).toBe(after);
          expect(document.activeElement).toBe(
            action === "retry" ? screen.getByRole("button", { name: "Försök igen" }) : composer()
          );
        }
      } finally {
        await act(async () => {
          gate.resolve();
          await change;
          await awaitPartnerUpdates();
        });
      }
      if (action !== "send") {
        expect(spies.sent).toHaveLength(1);
        fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
      }
      await screen.findByText("Gränsen är 700 000 kr.");
      const original = {
        text: "Visa stegen",
        body: { flow_draft_editing_allowed: false, files: withFile ? [{ id: "file-1" }] : [] }
      };
      expect(spies.sent).toMatchObject([original, original]);
      expect(composer().value).toBe(draft);
    }
  );

  it("keeps a second failure in the log after the server accepted the file in Ask", async () => {
    spies.mode = "late-context";
    const { appContext } = setupPdfUpload();
    const view = renderInApp(<Harness flowDraftEditingAllowed={false} />, { appContext });
    fireEvent.change(view.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
    });
    await waitFor(() => expect(screen.queryByText("Laddar upp…")).toBeNull());
    ask("Sammanfatta policyn");
    await waitFor(() => expect(spies.contextStream).not.toBeNull());
    await act(async () => spies.contextStream!.error(new Error("Anslutningen bröts")));
    view.rerender(<Harness flowDraftEditingAllowed />);
    const retry = () => screen.findByRole("button", { name: "Försök igen" });
    spies.mode = "fail";
    fireEvent.click(await retry());
    await screen.findByText("Något gick fel. Försök igen.");
    expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / }).value).toBe("");
    spies.mode = "answer";
    fireEvent.click(await retry());
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent.map(({ body }) => body)).toMatchObject(
      Array(3).fill({ flow_draft_editing_allowed: false, files: [{ id: "file-1" }] })
    );
  });

  it("restores the log retry when a card answer is stopped before the model save lands", async () => {
    spies.mode = "late-context";
    const view = renderInApp(
      <Harness initialMessages={askedForRecipient} flowDraftEditingAllowed={false} />
    );
    fireEvent.change(screen.getByRole("textbox", { name: /^Fråga / }), {
      target: { value: "Eget utkast" }
    });
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    await waitFor(() => expect(spies.contextStream).not.toBeNull());
    await act(async () => {
      spies.contextStream!.error(new Error("Anslutningen bröts"));
    });
    const log = within(screen.getByRole("log", { name: "Konversation" }));
    const retry = await log.findByRole("button", { name: "Försök igen" });
    view.rerender(<Harness initialMessages={askedForRecipient} flowDraftEditingAllowed />);

    let release!: () => void;
    const pending = new Promise<void>((resolve) => (release = resolve));
    const save = queuePartnerUpdate(() => pending);
    try {
      fireEvent.click(retry);
      expect(log.queryByText("Något gick fel. Försök igen.")).toBeNull();
      expect(log.queryByText(/läget Fråga ändrar inte flödet/)).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Avbryt nytt försök" }));
      expect(log.getByText("Något gick fel. Försök igen.")).toBeTruthy();
      expect(log.getByText(/läget Fråga ändrar inte flödet/)).toBeTruthy();
      expect(screen.queryByRole("radio")).toBeNull();
      expect(screen.getByDisplayValue("Eget utkast")).toBeTruthy();
      expect(document.activeElement).toBe(log.getByRole("button", { name: "Försök igen" }));
    } finally {
      await act(async () => {
        release();
        await save;
        await awaitPartnerUpdates();
      });
    }
    expect(spies.sent).toHaveLength(1);
    spies.mode = "answer";
    fireEvent.click(log.getByRole("button", { name: "Försök igen" }));
    await log.findByText("Gränsen är 700 000 kr.");
    const original = { text: "Nämnden", body: { flow_draft_editing_allowed: false } };
    expect(spies.sent).toMatchObject([original, original]);
    expect(screen.getByDisplayValue("Eget utkast")).toBeTruthy();
    expect(log.queryByRole("button", { name: "Försök igen" })).toBeNull();
  });

  it("lets a person shorten a card answer when a retry from the log exceeds context", async () => {
    spies.mode = "late-context";
    const view = renderInApp(
      <Harness initialMessages={askedForRecipient} flowDraftEditingAllowed={false} />
    );
    const answer = () => screen.getByRole("textbox", { name: "Eget svar eller tillägg" });
    const note = "Ett långt tillägg till nämnden";
    fireEvent.change(screen.getByRole("textbox", { name: /^Fråga / }), {
      target: { value: "Eget utkast" }
    });
    fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
    fireEvent.change(answer(), { target: { value: note } });
    fireEvent.keyDown(answer(), { key: "Enter" });
    await waitFor(() => expect(spies.contextStream).not.toBeNull());
    await act(async () => {
      spies.contextStream!.error(new Error("Anslutningen bröts"));
    });
    const log = within(screen.getByRole("log", { name: "Konversation" }));
    await log.findByRole("button", { name: "Försök igen" });
    expect(screen.queryByRole("radio")).toBeNull();

    view.rerender(<Harness initialMessages={askedForRecipient} flowDraftEditingAllowed />);
    spies.contextStream = null;
    fireEvent.click(log.getByRole("button", { name: "Försök igen" }));
    await rejectAfterSession();
    await waitFor(() => expect(log.getAllByText(/Ett långt tillägg/)).toHaveLength(2));
    expect(log.queryByRole("button", { name: "Försök igen" })).toBeNull();
    expect(screen.getByRole("radio", { name: /Nämnden/, checked: true })).toBeTruthy();
    expect(screen.getByDisplayValue(note)).toBe(answer());
    expect(screen.getByDisplayValue("Eget utkast")).toBeTruthy();
    expect(
      screen.getByText(/Om du ändrar texten skickas den i läget Redigera, som kan ändra utkastet/)
    ).toBeTruthy();

    spies.mode = "answer";
    fireEvent.change(answer(), { target: { value: "Kort" } });
    expect(
      screen.queryByText(/Om du ändrar texten skickas den i läget Redigera, som kan ändra utkastet/)
    ).toBeNull();
    fireEvent.keyDown(answer(), { key: "Enter" });
    await screen.findByText("Gränsen är 700 000 kr.");
    const original = {
      text: `Nämnden\n\n${note}`,
      body: { files: [], flow_draft_editing_allowed: false }
    };
    expect(spies.sent).toMatchObject([
      original,
      original,
      { text: "Nämnden\n\nKort", body: { files: [], flow_draft_editing_allowed: true } }
    ]);
    expect(screen.getByDisplayValue("Eget utkast")).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it.each(["unchanged", "edited"])(
    "keeps the card retry separate after two failures before streaming (%s)",
    async (answer) => {
      spies.mode = "fail";
      const view = renderInApp(
        <Harness initialMessages={askedForRecipient} flowDraftEditingAllowed={false} />
      );
      fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
      fireEvent.click(screen.getByRole("button", { name: "Svara" }));
      await screen.findByRole("button", { name: "Försök igen" });
      ask("En annan fråga");
      const log = within(screen.getByRole("log", { name: "Konversation" }));
      await log.findByRole("button", { name: "Försök igen" });

      view.rerender(<Harness initialMessages={askedForRecipient} flowDraftEditingAllowed />);
      const card = within(screen.getByRole("region", { name: "Vem ska läsa PM:et?" }));
      const edited = answer === "edited";
      spies.mode = "answer";
      if (edited) {
        fireEvent.click(card.getByRole("radio", { name: /Ledningen/ }));
        fireEvent.click(card.getByRole("button", { name: "Svara" }));
      } else {
        fireEvent.click(
          card.getByRole("button", { name: "Försök igen", description: /ändrar inte flödet/ })
        );
      }
      await screen.findByText("Gränsen är 700 000 kr.");
      expect(spies.sent).toMatchObject([
        { text: "Nämnden", body: { flow_draft_editing_allowed: false } },
        { text: "En annan fråga", body: { flow_draft_editing_allowed: false } },
        {
          text: edited ? "Ledningen" : "Nämnden",
          body: { flow_draft_editing_allowed: edited, files: [] }
        }
      ]);
      expect(screen.getByDisplayValue("En annan fråga")).toBeTruthy();
      expect(screen.queryByRole("radio")).toBeNull();
    }
  );

  it.each([
    { newSession: false, retyped: false },
    { newSession: true, retyped: false },
    { newSession: true, retyped: true }
  ])(
    "protects only untouched Ask text (new session $newSession, typed again $retyped)",
    async ({ newSession, retyped }) => {
      const view = renderInApp(<Harness flowDraftEditingAllowed={false} />);
      ask("Beskriv flödet");
      await screen.findByRole("button", { name: "Försök igen" });
      view.rerender(
        <Harness
          flowDraftEditingAllowed
          composerLabel="Beskriv ändringen i flödet"
          conversation={newSession ? { key: "new-session" } : undefined}
        />
      );
      const field = screen.getByRole("textbox", { name: /^Fråga / });
      expect(
        screen.getByText(/Om du ändrar texten skickas den i läget Redigera och kan ändra utkastet/)
      ).toBeTruthy();
      expect(screen.getByDisplayValue("Beskriv flödet")).toBe(field);
      if (retyped) {
        fireEvent.change(field, { target: { value: "" } });
        fireEvent.change(field, { target: { value: "Beskriv flödet" } });
        expect(screen.getByRole("textbox", { name: "Beskriv ändringen i flödet" })).toBe(field);
        expect(
          screen.queryByText(
            /Om du ändrar texten skickas den i läget Redigera och kan ändra utkastet/
          )
        ).toBeNull();
      }
      spies.mode = "answer";
      fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
      await screen.findByText("Gränsen är 700 000 kr.");
      expect(spies.sent[1]).toMatchObject({
        text: "Beskriv flödet",
        body: { flow_draft_editing_allowed: retyped }
      });
    }
  );

  it("retries the original Ask request independently of an over-limit Edit draft", async () => {
    const view = renderInApp(<Harness flowDraftEditingAllowed={false} />);
    ask("Beskriv flödet");
    const retry = await screen.findByRole("button", { name: "Försök igen" });
    view.rerender(<Harness flowDraftEditingAllowed />);
    spies.overLimit = true;
    const field = screen.getByDisplayValue("Beskriv flödet");
    fireEvent.change(field, { target: { value: "Ett större utkast" } });
    await screen.findByText(/beräknas ta mer plats än modellen har kvar/);
    spies.mode = "answer";
    fireEvent.click(retry);
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent[1]).toMatchObject({
      text: "Beskriv flödet",
      body: { flow_draft_editing_allowed: false }
    });
    expect(screen.getByDisplayValue("Ett större utkast")).toBeTruthy();
  });

  it.each(["message", "card"])("keeps an Ask %s in Ask when retried in Edit", async (source) => {
    const initialMessages = source === "card" ? askedForRecipient : undefined;
    const view = renderInApp(
      <Harness initialMessages={initialMessages} flowDraftEditingAllowed={false} />
    );
    if (source === "card") {
      fireEvent.click(screen.getByRole("radio", { name: /Nämnden/ }));
      fireEvent.click(screen.getByRole("button", { name: "Svara" }));
    } else {
      ask("Beskriv flödet");
    }
    await screen.findByRole("button", { name: "Försök igen" });
    view.rerender(<Harness initialMessages={initialMessages} flowDraftEditingAllowed />);
    const retry = screen.getByRole("button", {
      name: "Försök igen",
      description:
        source === "message"
          ? /Om du ändrar texten skickas den i läget Redigera och kan ändra utkastet/
          : /läget Fråga ändrar inte flödet/
    });
    spies.mode = "answer";
    fireEvent.click(retry);
    await screen.findByText("Gränsen är 700 000 kr.");
    expect(spies.sent.map(({ body }) => body)).toMatchObject([
      { flow_draft_editing_allowed: false },
      { flow_draft_editing_allowed: false }
    ]);
    ask("Lägg till ett steg");
    await waitFor(() =>
      expect(spies.sent[2]?.body).toMatchObject({ flow_draft_editing_allowed: true })
    );
  });
});

describe("ChatView with a saved question that got no answer", () => {
  const unanswered: EneoUIMessage[] = [
    {
      id: "m1-q",
      role: "user",
      parts: [{ type: "text", text: "Sammanfatta brevet" }],
      metadata: { files: [], unanswered: true }
    }
  ];

  it.each(["fail", "late-context"] as const)(
    "keeps a failed Ask retry out of the Edit composer (%s)",
    async (failure) => {
      spies.mode = failure;
      renderInApp(<Harness flowDraftEditingAllowed initialMessages={unanswered} />);
      const log = within(screen.getByRole("log", { name: "Konversation" }));
      fireEvent.click(log.getByRole("button", { name: "Försök igen" }));
      if (failure === "late-context") await rejectAfterSession();
      else await screen.findByText("Något gick fel. Försök igen.");
      const composer = screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^Fråga / });
      expect(composer.value).toBe("");
      spies.mode = "answer";
      fireEvent.click(log.getByRole("button", { name: "Försök igen" }));
      await screen.findByText("Gränsen är 700 000 kr.");
      const original = { text: "Sammanfatta brevet", body: { flow_draft_editing_allowed: false } };
      expect(spies.sent).toMatchObject([original, original]);
    }
  );

  it.each([undefined, true])(
    "retries unanswered messages without assuming edit mode (%s)",
    async (editing) => {
      spies.mode = "answer";
      renderInApp(<Harness flowDraftEditingAllowed={editing} initialMessages={unanswered} />);

      expect(screen.getByText("Det kom inget svar på frågan.")).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
      await waitFor(() => expect(spies.sent).toHaveLength(1));
      expect(spies.sent[0]!.text).toBe("Sammanfatta brevet");
      expect(spies.sent[0]!.body).toMatchObject({
        flow_draft_editing_allowed: editing === undefined ? undefined : false
      });
      await waitFor(() => expect(screen.queryByText("Det kom inget svar på frågan.")).toBeNull());
    }
  );
});
