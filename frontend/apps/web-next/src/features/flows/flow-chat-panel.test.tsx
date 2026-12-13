// @vitest-environment jsdom
import type { ChatView } from "@/features/chat/chat-view";
import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChatReferences } from "@/features/chat/chat-references";
import messages from "@/lib/i18n/messages/sv.json";
import english from "@/lib/i18n/messages/en.json";
import { testTranslator } from "@/test/i18n";
import { renderInApp } from "@/test/render";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import { FlowChatPanel } from "./flow-chat-panel";
import { flowPermissions, makeFlow, makeStep } from "./flow-fixtures";
import { flowKeys, type FlowAuthoringChat, type FlowPublic } from "./flows-api";

const draft = vi.hoisted(() => ({
  answering: false,
  text: "",
  answer: "",
  startLineAtEnd: vi.fn(),
  insertText: vi.fn(),
  token: vi.fn(),
  queue: vi.fn<(check: (question: string) => string | undefined) => void>()
}));
const api = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn(), PATCH: vi.fn() }));

function MockComposer({ onComposer }: Pick<ChatReferences, "onComposer">) {
  useEffect(() => {
    onComposer?.({
      startLineAtEnd: draft.startLineAtEnd,
      insertText: draft.insertText,
      insertToken: draft.token
    });
    return () => onComposer?.(null);
  }, [onComposer]);
  return null;
}

vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/spaces/use-space", async () => {
  const { useSpaceFromQuery } = await import("@/features/spaces/testing/space-query");
  const { makeSpace } = await import("@/features/spaces/testing/space-fixture");
  // A personal space: its own chat lists other conversations, the flow chat must not.
  const overrides = {
    personal: true,
    completion_models: [{ id: "model-1", name: "Model 1", supports_tool_calling: true }]
  };
  return { useSpace: () => useSpaceFromQuery(() => makeSpace({ overrides })) };
});
// The conversation is the chat feature's; the panel decides its welcome, footer and placeholder.
vi.mock("@/features/chat/chat-view", () => ({
  ChatView: ({
    references,
    flowDraftEditingAllowed,
    footerActions,
    sendUnavailable,
    recheckSend,
    answerContext,
    placeholder,
    composerLabel,
    partner
  }: {
    references: ChatReferences;
    flowDraftEditingAllowed?: boolean;
    footerActions?: React.ComponentProps<typeof ChatView>["footerActions"];
    sendUnavailable?: string;
    recheckSend: (question: string) => string | undefined;
    answerContext?: { hint: string; readOnly: boolean };
    placeholder?: string;
    composerLabel?: string;
    partner?: { description?: string; personalSpace?: boolean };
  }) => (
    <div>
      {draft.answer && references.answerPreview?.(draft.answer)?.content}
      <MockComposer onComposer={references.onComposer} />
      <button type="button" onClick={() => draft.queue(recheckSend)}>
        Queue
      </button>
      <p>{partner?.description}</p>
      {partner?.personalSpace ? <p>personal lists</p> : null}
      {footerActions?.(false, draft.answering, draft.text)}
      {sendUnavailable && <p>{sendUnavailable}</p>}
      <p>{answerContext?.hint}</p>
      <p>{placeholder}</p>
      <p>composer: {composerLabel ?? "partner"}</p>
      <p>editing: {String(flowDraftEditingAllowed)}</p>
    </div>
  )
}));

function refuseChat(body: Record<string, unknown>) {
  api.POST.mockResolvedValue({ error: body, response: new Response(null, { status: 400 }) });
}

function renderPanel(
  flow: FlowPublic = makeFlow(),
  onAskChat?: (text: string) => void,
  queryClient?: ReturnType<typeof renderInApp>["queryClient"]
) {
  return renderInApp(
    <FlowChatPanel
      flow={flow}
      onFlowMayHaveChanged={() => {}}
      onRefused={() => {}}
      onComposer={() => {}}
      onAskChat={onAskChat}
    />,
    { queryClient }
  );
}

/** The chat opens, with its assistant and an empty conversation, in the given mode. */
function openChat(editing: boolean, modelId?: string) {
  const ok = (data: unknown) => ({ data, response: new Response(null, { status: 200 }) });
  api.POST.mockResolvedValue(
    ok({
      flow_id: "flow-1",
      assistant_id: "assistant-chat",
      session_id: "session-1",
      editing,
      completion_model_id: modelId
    })
  );
  api.GET.mockImplementation(async (path: string) =>
    path === "/api/v1/assistants/{id}/"
      ? ok({ id: "assistant-chat", name: "Medborgarbrev", mcp_servers: [] })
      : ok({ id: "session-1", name: "", messages: [] })
  );
}

/** The status of the banner around the given text. */
async function bannerStatus(text: string) {
  const description = await screen.findByText(text);
  return description.closest(".astryx-banner")?.getAttribute("data-status");
}

afterEach(() => {
  draft.answering = false;
  draft.answer = "";
  draft.text = "";
  cleanup();
  vi.clearAllMocks();
});

describe("FlowChatPanel when the chat cannot open", () => {
  it.each(["permission revoked", "403 on refetch"])(
    "disconnects a previously available chat and stops fetching it after %s",
    async (reason) => {
      openChat(true);
      const flow = makeFlow();
      const onComposer = vi.fn();
      const props = {
        onComposer,
        onAskChat: vi.fn(),
        onFlowMayHaveChanged: vi.fn(),
        onRefused: vi.fn()
      };
      const { rerender, queryClient } = renderInApp(<FlowChatPanel {...props} flow={flow} />);
      await screen.findByRole("button", { name: "Läge: Redigera" });
      expect(onComposer).toHaveBeenLastCalledWith(expect.anything());
      const queryKey = flowKeys.authoringChat(flow.id);
      if (reason === "permission revoked") {
        const restricted = { ...flow, permissions: flowPermissions({ can_edit: false }) };
        rerender(<FlowChatPanel {...props} flow={restricted} />);
      } else {
        api.POST.mockResolvedValueOnce({
          error: {},
          response: new Response(null, { status: 403 })
        });
        await act(async () => {
          await queryClient.invalidateQueries({ queryKey });
        });
      }

      expect(await bannerStatus(messages.flows_chat_no_access)).toBe("info");
      expect(onComposer).toHaveBeenLastCalledWith(null);
      expect(screen.queryByText(/^composer:/)).toBeNull();
      expect(screen.queryByRole("button", { name: messages.flows_chat_settings })).toBeNull();
      expect(
        screen.queryByRole("button", { name: messages.flows_chat_new_conversation })
      ).toBeNull();
      expect(screen.queryByRole("button", { name: messages.flow_suggestions_optimize })).toBeNull();
      expect(screen.queryByRole("button", { name: messages.flows_chat_mode_retry })).toBeNull();
      await act(async () => {
        window.dispatchEvent(new Event("visibilitychange"));
        await queryClient.invalidateQueries({ queryKey });
      });
      expect(api.POST).toHaveBeenCalledTimes(reason === "permission revoked" ? 1 : 2);
      expect(api.GET).toHaveBeenCalledTimes(2);
      expect(api.PATCH).not.toHaveBeenCalled();
    }
  );

  it("checks restored access from scratch without reviving a denied chat on a transient error", async () => {
    openChat(true);
    const { queryClient } = renderPanel();
    await screen.findByRole("button", { name: "Läge: Redigera" });
    api.POST.mockResolvedValueOnce({ error: {}, response: new Response(null, { status: 403 }) });
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: flowKeys.authoringChat("flow-1") });
    });
    const check = await screen.findByRole("button", { name: messages.flows_chat_check_access });
    api.POST.mockResolvedValueOnce({ error: {}, response: new Response(null, { status: 503 }) });
    fireEvent.click(check);
    await screen.findByText(messages.flows_chat_failed);
    expect(screen.queryByText(/^composer:/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Försök igen/ }));
    await screen.findByRole("button", { name: "Läge: Redigera" });
    expect(api.POST).toHaveBeenCalledTimes(4);
  });

  it("checks the original send against the latest mode and settings without another read", async () => {
    openChat(true);
    const { queryClient } = renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Queue" }));
    const [check] = draft.queue.mock.calls[0]!;
    const key = flowKeys.authoringChat("flow-1");
    const saved = queryClient.getQueryData<FlowAuthoringChat>(key);
    queryClient.setQueryData(flowKeys.flow("flow-1"), makeFlow());
    expect(check("Beskriv flödet")).toBeUndefined();
    await act(async () => {
      for (const changed of [
        { editing: false },
        { session_id: "new" },
        { assistant_id: "another" },
        { completion_model_id: "model-1" },
        { default_completion_model_id: "model-1" },
        { reasoning_effort: "high" }
      ]) {
        queryClient.setQueryData(key, { ...saved, ...changed });
        expect(check("Beskriv flödet")).toBe(messages.flows_chat_send_interrupted);
      }
      queryClient.setQueryData(key, saved);
      expect(check("Beskriv flödet")).toBeUndefined();
    });
    expect(api.POST).toHaveBeenCalledTimes(1);
    api.GET.mockResolvedValueOnce({ error: {}, response: new Response(null, { status: 503 }) });
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: ["assistants", "assistant-chat"] });
      expect(check("Beskriv flödet")).toBe(messages.flows_chat_send_interrupted);
    });
  });

  it("keeps a queued Ask on its chosen model when only the unused default changes", async () => {
    openChat(false, "model-1");
    const flow = makeFlow();
    const { queryClient } = renderPanel(flow);
    const key = flowKeys.authoringChat(flow.id);
    queryClient.setQueryData(flowKeys.flow(flow.id), flow);
    fireEvent.click(await screen.findByRole("button", { name: "Queue" }));
    const [check] = draft.queue.mock.calls[0]!;
    const chat = queryClient.getQueryData<FlowAuthoringChat>(key);
    queryClient.setQueryData(key, { ...chat, default_completion_model_id: "new-default" });
    expect(check("Läs dokumentet")).toBeUndefined();
    queryClient.setQueryData(key, { ...chat, completion_model_id: null });
    expect(check("Läs dokumentet")).toBe(messages.flows_chat_send_interrupted);
    queryClient.setQueryData(key, chat);
    queryClient.setQueryData(
      ["spaces", "space-1"],
      makeSpace({ overrides: { personal: true, completion_models: [] } })
    );
    expect(check("Läs dokumentet")).toBe(messages.flows_chat_send_interrupted);
  });

  it("does not turn a question queued on a published flow into an edit", async () => {
    openChat(true);
    const flow = makeFlow({ published_version: 1 });
    const { queryClient } = renderPanel(flow);
    const key = flowKeys.flow(flow.id);
    queryClient.setQueryData(key, flow);
    fireEvent.click(await screen.findByRole("button", { name: "Queue" }));
    const [check] = draft.queue.mock.calls[0]!;
    expect(check("Beskriv flödet")).toBeUndefined();
    // The preference is still Edit. Only the publication made the chat read-only.
    queryClient.setQueryData(key, { ...flow, published_version: null });
    expect(check("Beskriv flödet")).toBe(messages.flows_chat_send_interrupted);
    expect(api.PATCH).not.toHaveBeenCalled();
  });

  it("offers a failed flow read again without restarting the conversation", async () => {
    openChat(true);
    const props = {
      flow: makeFlow(),
      onComposer: vi.fn(),
      onRefused: vi.fn(),
      onFlowMayHaveChanged: vi.fn()
    };
    const retry = vi.fn();
    const view = renderInApp(<FlowChatPanel {...props} />);
    const composer = await screen.findByText(/^composer:/);
    view.rerender(<FlowChatPanel {...props} flowRetry={{ run: retry, busy: false }} />);
    expect(screen.getByText(messages.flows_chat_flow_failed)).toBeTruthy();
    const button = screen.getByRole("button", { name: messages.flows_chat_flow_retry });
    button.focus();
    fireEvent.click(button);
    view.rerender(<FlowChatPanel {...props} flowRetry={{ run: retry, busy: true }} />);
    fireEvent.click(button);
    expect(retry).toHaveBeenCalledTimes(1);
    view.rerender(<FlowChatPanel {...props} />);
    expect(screen.getByText(/^composer:/)).toBe(composer);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Läge: Redigera" }));
    expect(api.PATCH).not.toHaveBeenCalled();
  });

  it("keeps the mounted conversation on a temporary assistant refresh failure", async () => {
    openChat(true);
    const { queryClient } = renderPanel();
    const composer = await screen.findByText(/^composer:/);
    api.GET.mockResolvedValueOnce({ error: {}, response: new Response(null, { status: 503 }) });
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: ["assistants", "assistant-chat"] });
    });
    expect(await screen.findByText(messages.flows_chat_refresh_failed)).toBeTruthy();
    expect(screen.getByText(/^composer:/)).toBe(composer);
    const retry = screen.getByRole("button", { name: messages.flows_chat_refresh_retry });
    retry.focus();
    fireEvent.click(retry);
    expect(await screen.findByRole("button", { name: "Läge: Redigera" })).toBe(
      document.activeElement
    );
    expect(screen.getByText(/^composer:/)).toBe(composer);
  });

  it("says in Swedish who declares a model's limits, as a warning", async () => {
    refuseChat({
      message: "Unknown model capacity: max_input_tokens",
      code: "unknown_model_capacity",
      eneo_error_code: 9074
    });
    renderPanel();

    expect(await bannerStatus(messages.flows_chat_model_capacity_unknown)).toBe("warning");
    expect(screen.getByText(messages.flows_chat_unavailable)).toBeTruthy();
    expect(screen.queryByText(/Unknown model capacity/)).toBeNull();
  });

  it("gives a missing model its own text, as information", async () => {
    refuseChat({
      message: "No model.",
      code: "flow_authoring_chat_no_model",
      eneo_error_code: 9007
    });
    renderPanel();

    expect(await bannerStatus(messages.flows_chat_no_model)).toBe("info");
  });

  it("uses the flow catalog's sentence for a refusal it has one for", async () => {
    refuseChat({
      message: "The reasoning effort is not supported.",
      code: "flow_authoring_reasoning_effort_unsupported",
      eneo_error_code: 9007
    });
    renderPanel();

    expect(
      await screen.findByText(messages.flow_error_flow_authoring_reasoning_effort_unsupported)
    ).toBeTruthy();
    expect(screen.queryByText(/not supported/)).toBeNull();
  });

  it("never shows the core's English for a refusal it has no text for", async () => {
    refuseChat({ message: "Something internal went sideways.", code: "brand_new_refusal" });
    renderPanel();

    expect(await screen.findByText(messages.request_failed)).toBeTruthy();
    expect(screen.queryByText(/sideways/)).toBeNull();
  });
});

describe("FlowChatPanel sketch request", () => {
  it("only prepares a question in Ask, leaving the session and mode alone", async () => {
    openChat(false);
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Skiss" }));
    expect(draft.token).toHaveBeenCalledWith(
      expect.objectContaining({ value: messages.flows_chat_sketch_request })
    );
    expect(api.PATCH).not.toHaveBeenCalled();
    expect(api.POST).toHaveBeenCalledTimes(1);
  });

  it("can dismiss the sketch prompt without changing mode or inserting a request", async () => {
    openChat(true);
    const { queryClient } = renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Skiss" }));
    expect(await screen.findByRole("button", { name: "Byt till Fråga" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: messages.cancel }));
    expect(screen.queryByRole("button", { name: "Byt till Fråga" })).toBeNull();
    expect(screen.getByRole("button", { name: "Läge: Redigera" })).toBeTruthy();
    expect(draft.token).not.toHaveBeenCalled();
    expect(api.PATCH).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Queue" }));
    queryClient.setQueryData(flowKeys.flow("flow-1"), makeFlow());
    expect(draft.queue.mock.calls[0]![0]("My draft " + english.flows_chat_sketch_request)).toBe(
      messages.flows_chat_sketch_send_in_ask
    );
    expect(draft.queue.mock.calls[0]![0]("My draft " + messages.flows_chat_sketch_request)).toBe(
      messages.flows_chat_sketch_send_in_ask
    );
  });

  it.each([messages, english])(
    "blocks duplicates and switching to Edit across locales (%#)",
    async (catalog) => {
      openChat(false);
      draft.text = "Beskriv beslutet.\n" + catalog.flows_chat_sketch_request;
      renderPanel();
      expect(await screen.findByRole("button", { name: "Om skiss" })).toBeTruthy();
      expect(draft.token).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Läge: Fråga" }));
      expect(
        (await screen.findByRole("menuitemradio", { name: /Redigera/ })).getAttribute(
          "aria-disabled"
        )
      ).toBe("true");
      expect(api.PATCH).not.toHaveBeenCalled();
    }
  );
});

describe("FlowChatPanel on a published flow", () => {
  it("appends a sketch question in Ask even when Edit was saved", async () => {
    const t = testTranslator("sv");
    openChat(true);
    draft.answer = "```flow\n1. Läs ansökan <- 0\n2. Granska <- 1\n```";
    renderPanel(makeFlow({ published_version: 1 }));

    fireEvent.click(await screen.findByRole("button", { name: messages.flows_diagram_ask_step }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Steg 2 · Granska/ }));

    expect(draft.startLineAtEnd).toHaveBeenCalledBefore(draft.insertText);
    expect(draft.insertText).toHaveBeenCalledExactlyOnceWith(
      t("flows_diagram_ask_question", { order: 2, name: "Granska", sources: "Steg 1" })
    );
    expect(screen.getByRole("button", { name: "Läge: Fråga" })).toBeTruthy();
    expect(draft.queue).not.toHaveBeenCalled();
    expect(api.PATCH).not.toHaveBeenCalled();
    expect(api.POST).toHaveBeenCalledTimes(1);
  });

  it("says the chat cannot change it and offers no edit mode, even one saved before", async () => {
    openChat(true);
    renderPanel(makeFlow({ published_version: 1 }));

    expect(await screen.findByText(messages.flows_chat_published_intro)).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Läge: Fråga" }));
    const edit = await screen.findByRole("menuitemradio", { name: /Redigera/ });
    expect(edit.getAttribute("aria-disabled")).toBe("true");
    expect(edit.textContent).toContain(messages.flows_chat_mode_edit_published);
    expect(screen.getByText(messages.flows_chat_placeholder_ask)).toBeTruthy();
    expect(screen.getByText(messages.flows_chat_answer_ask)).toBeTruthy();
    expect(screen.getByText("composer: partner")).toBeTruthy();
    // The welcome promises no changes either.
    expect(screen.getByText(messages.flows_chat_partner_description_published)).toBeTruthy();
    expect(screen.queryByText(messages.flows_chat_partner_description)).toBeNull();
  });
});

describe("FlowChatPanel mode changes", () => {
  it("asks before risking an unsent answer on entry to edit mode", async () => {
    draft.answering = true;
    openChat(false);
    api.PATCH.mockResolvedValueOnce({
      data: { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "new", editing: true },
      response: new Response(null, { status: 200 })
    });
    renderPanel();
    const chooseEdit = async () => {
      fireEvent.click(await screen.findByRole("button", { name: "Läge: Fråga" }));
      fireEvent.click(await screen.findByRole("menuitemradio", { name: /Redigera/ }));
      await screen.findByRole("alertdialog", { name: "Byta till Redigera?" });
    };
    await chooseEdit();
    fireEvent.click(screen.getByRole("button", { name: "Fortsätt svara" }));
    expect(api.PATCH).not.toHaveBeenCalled();
    await chooseEdit();
    fireEvent.click(screen.getByRole("button", { name: "Byt till Redigera" }));
    await screen.findByRole("button", { name: "Läge: Redigera" });
    expect(api.PATCH).toHaveBeenCalledTimes(1);
  });

  it("keeps the active draft on an edit restart after returning to the panel", async () => {
    openChat(false);
    let finish!: (response: unknown) => void;
    api.PATCH.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
    const panel = renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Läge: Fråga" }));
    fireEvent.click(await screen.findByRole("menuitemradio", { name: /Redigera/ }));
    await screen.findByRole("button", { name: "Byter läge…" });
    panel.unmount();
    renderPanel(makeFlow(), undefined, panel.queryClient);
    const composer = await screen.findByText("composer: " + messages.flows_chat_message);
    const updated = {
      data: {
        flow_id: "flow-1",
        assistant_id: "assistant-chat",
        session_id: "session-2",
        editing: true
      },
      response: new Response()
    };
    api.POST.mockResolvedValue(updated);
    await act(async () => {
      window.dispatchEvent(new Event("visibilitychange"));
    });
    expect(api.POST).toHaveBeenCalledTimes(1);
    finish(updated);
    await screen.findByRole("button", { name: "Läge: Redigera" });
    expect(screen.getByText("composer: " + messages.flows_chat_composer_label_edit)).toBe(composer);
  });

  it("waits for the saved mode and requests a fresh read on failure", async () => {
    openChat(true);
    let fail!: (reason: Error) => void;
    api.PATCH.mockImplementationOnce(() => new Promise((_resolve, reject) => (fail = reject)));
    const panel = renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Läge: Redigera" }));
    fireEvent.click(await screen.findByRole("menuitemradio", { name: /Fråga/ }));
    expect(
      await screen.findByText("Vänta med att skicka tills chattläget har ändrats.", {
        selector: "p"
      })
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Läge: Fråga" })).toBeNull();

    // A round trip to the flow list must not release the pending switch.
    panel.unmount();
    renderPanel(makeFlow(), undefined, panel.queryClient);
    expect(await screen.findByRole("button", { name: "Byter läge…" })).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Chattinställningar" }).getAttribute("aria-disabled")
    ).toBe("true");
    refuseChat({ message: "Failed to verify" });
    fail(new Error("Lost response"));
    const retry = await screen.findByRole("button", { name: "Kontrollera läget igen" });
    expect(screen.getByText(messages.flows_chat_mode_unknown, { selector: "p" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Läge: Redigera" })).toBeNull();

    // Neither tab focus nor a background invalidation may replace the
    // unconfirmed session before the person has checked their draft.
    const reads = api.POST.mock.calls.length;
    await act(async () => {
      window.dispatchEvent(new Event("visibilitychange"));
      await panel.queryClient.invalidateQueries({ queryKey: flowKeys.authoringChat("flow-1") });
    });
    expect(api.POST).toHaveBeenCalledTimes(reads);
    openChat(false);
    retry.focus();
    fireEvent.click(retry);
    expect(await screen.findByRole("button", { name: "Läge: Fråga" })).toBe(document.activeElement);
    expect(screen.queryByText(messages.flows_chat_mode_unknown, { selector: "p" })).toBeNull();
    expect(api.PATCH).toHaveBeenCalledTimes(1);
  });

  it("keeps a draft's saved edit mode, without an intro", async () => {
    openChat(true);
    renderPanel(makeFlow({ published_version: null }));

    expect(await screen.findByRole("button", { name: "Läge: Redigera" })).toBeTruthy();
    expect(screen.getByText("editing: true")).toBeTruthy();
    expect(screen.getByText(messages.flows_chat_placeholder_edit)).toBeTruthy();
    expect(screen.getByText(messages.flows_chat_answer_edit)).toBeTruthy();
    expect(screen.queryByText(messages.flows_chat_published_intro)).toBeNull();
    expect(screen.getByText(messages.flows_chat_partner_description)).toBeTruthy();
    // The composer is named by what a message does in Redigera.
    expect(screen.getByText(`composer: ${messages.flows_chat_composer_label_edit}`)).toBeTruthy();
    // In a personal space too, the flow chat lists no other conversations.
    expect(screen.queryByText("personal lists")).toBeNull();
  });

  it("promises building steps only in Redigera", async () => {
    openChat(false);
    renderPanel(makeFlow({ published_version: null }));

    expect(await screen.findByRole("button", { name: "Läge: Fråga" })).toBeTruthy();
    expect(screen.getByText("editing: false")).toBeTruthy();
    expect(screen.getByText(messages.flows_chat_partner_description_ask)).toBeTruthy();
    expect(screen.queryByText(messages.flows_chat_partner_description)).toBeNull();
  });
});

describe("FlowChatPanel's suggestion shortcut", () => {
  it("is offered only once the flow has a step", async () => {
    openChat(false);
    const { unmount } = renderPanel(makeFlow({ steps: [] }), () => {});
    expect(await screen.findByRole("button", { name: "Läge: Fråga" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flow_suggestions_optimize })).toBeNull();
    unmount();

    renderPanel(makeFlow({ steps: [makeStep(1)] }), () => {});
    expect(
      await screen.findByRole("button", { name: messages.flow_suggestions_optimize })
    ).toBeTruthy();
  });
});
