// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { clearChatDrafts } from "@/features/chat/use-chat-draft";
import messages from "@/lib/i18n/messages/sv.json";
import { renderInApp, testAppContext } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { FlowChatPanel } from "./flow-chat-panel";
import { flowKeys } from "./flows-api";
import { makeFlow } from "./flow-fixtures";

const api = vi.hoisted(() => ({
  GET: vi.fn(),
  POST: vi.fn(),
  PATCH: vi.fn(),
  DELETE: vi.fn(async () => ({ response: new Response(null, { status: 204 }) }))
}));
const sendMessages = vi.hoisted(() => vi.fn());
vi.mock("@/lib/chat/transport", () => ({
  createChatTransport: () => ({ sendMessages, reconnectToStream: async () => null })
}));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/spaces/use-space", async () => {
  const { useSpaceFromQuery } = await import("@/features/spaces/testing/space-query");
  const { makeSpace } = await import("@/features/spaces/testing/space-fixture");
  return { useSpace: () => useSpaceFromQuery(() => makeSpace()) };
});

afterEach(() => {
  cleanup();
  clearChatDrafts();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function composeDraft({
  retry = false,
  waiting = false,
  saving = false,
  reset = "immediate"
} = {}) {
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => {
    finish = resolve;
  });
  setViewport(retry ? "phone" : "desktop");
  vi.stubGlobal(
    "URL",
    class extends URL {
      static override createObjectURL() {
        return "blob:policy";
      }
      static override revokeObjectURL = vi.fn();
    }
  );
  const ok = (data: unknown) => ({ data, response: new Response() });
  const flow = makeFlow();
  let chat = {
    flow_id: flow.id,
    assistant_id: "assistant-chat",
    session_id: "old",
    editing: false
  };
  let failRead = retry;
  api.GET.mockImplementation(async (path: string) =>
    path === "/api/v1/assistants/{id}/"
      ? ok({
          id: chat.assistant_id,
          name: "Medborgarbrev",
          completion_model: { id: "model-1", name: "Provmodell" },
          mcp_servers: []
        })
      : ok({ id: chat.session_id, messages: [] })
  );
  api.POST.mockImplementation(async (path: string) => {
    if (path === "/api/v1/files/") {
      if (waiting) await pending;
      return ok({ id: "file-1", name: "Policy.pdf", mimetype: "application/pdf", size: 4 });
    }
    if (path === "/api/v1/flows/{id}/authoring-chat/{session_id}/conversations/") {
      const updated = { ...chat, session_id: "new" };
      chat = updated;
      if (reset !== "immediate") await pending;
      if (reset === "lost") throw new Error("Lost response");
      return ok(updated);
    }
    if (path !== "/api/v1/flows/{id}/authoring-chat/") return ok({});
    if (chat.session_id !== "old" && failRead) {
      failRead = false;
      throw new Error("Offline");
    }
    return ok(chat);
  });
  api.PATCH.mockImplementation(async () => {
    // A recheck can find a new session still in Ask, e.g. after another tab acts.
    chat = { ...chat, session_id: "session-2", editing: !retry };
    throw new Error("Lost response");
  });

  const appContext = testAppContext({
    limits: {
      attachments: {
        formats: [{ mimetype: "application/pdf", extensions: ["pdf"], size: 1000, vision: false }]
      }
    }
  });
  const { container, queryClient } = renderInApp(
    <FlowChatPanel
      flow={flow}
      onFlowMayHaveChanged={vi.fn()}
      onRefused={vi.fn()}
      onComposer={vi.fn()}
    />,
    { appContext }
  );
  queryClient.setQueryData(flowKeys.flow(flow.id), flow);
  const mode = await screen.findByRole("button", { name: "Läge: Fråga" });
  const field = screen.getByRole("combobox", { name: "Fråga Flödesassistenten" });
  field.textContent = "Läs underlaget";
  fireEvent.input(field);
  fireEvent.change(container.querySelector('input[type="file"]')!, {
    target: { files: [new File(["%PDF"], "Policy.pdf", { type: "application/pdf" })] }
  });
  await screen.findByRole("list", { name: "1 bilaga bifogad" });
  return {
    field,
    mode,
    current: () => chat,
    async finishReset() {
      await waitFor(() => expect(chat.session_id).toBe("new"));
      // The server has committed the reset. A focus read observes it before the POST returns.
      act(() => {
        window.dispatchEvent(new Event("visibilitychange"));
      });
      const key = flowKeys.authoringChat(flow.id);
      await waitFor(() =>
        expect(queryClient.getQueryData(key)).toMatchObject({ session_id: "new" })
      );
      window.dispatchEvent(new Event("pagehide"));
      const scope = "eneo:chat-draft:tenant-1.user-1|assistant:assistant-chat:";
      expect(sessionStorage.getItem(scope + "old")).toBe("Läs underlaget");
      expect(sessionStorage.getItem(scope + "new")).toBeNull();
      expect(screen.queryByText(messages.flows_chat_recover_title)).toBeNull();
      expect(api.DELETE).not.toHaveBeenCalled();
      expect(sendMessages).not.toHaveBeenCalled();
      if (reset === "superseded") {
        chat = { ...chat, session_id: "later" };
        await act(() => queryClient.refetchQueries({ queryKey: key }));
      }
      finish();
      await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
      expect(queryClient.getQueryData(key)).toMatchObject({ session_id: chat.session_id });
    },
    async refetch(sessionId: string, settingsReply = false) {
      if (saving) {
        const save = queryClient.getMutationCache().build(queryClient, {
          mutationKey: flowKeys.chatSettings(flow.id),
          mutationFn: () => pending
        });
        void save.execute(undefined);
      }
      chat = { ...chat, session_id: sessionId, editing: true };
      const key = flowKeys.authoringChat(flow.id);
      if (settingsReply) {
        act(() => {
          queryClient.setQueryData(key, chat);
        });
      } else {
        await act(() => queryClient.refetchQueries({ queryKey: key }));
      }
      finish();
    }
  };
}

it.each(["immediate", "delayed"])(
  "starts empty after a deliberate reset (%s reply)",
  async (reset) => {
    const { field, finishReset } = await composeDraft({ reset });
    fireEvent.click(screen.getByRole("button", { name: "Ny konversation" }));
    fireEvent.click(await screen.findByRole("button", { name: "Starta ny konversation" }));
    if (reset === "delayed") await finishReset();
    await waitFor(() => expect(field.isConnected).toBe(false));
    const next = await screen.findByRole("combobox", { name: "Fråga Flödesassistenten" });
    expect(next.textContent).toBe("");
    expect(screen.queryByRole("button", { name: messages.flows_chat_recover_keep })).toBeNull();
    expect(api.DELETE).toHaveBeenCalledExactlyOnceWith("/api/v1/files/{id}/", {
      params: { path: { id: "file-1" } }
    });
    expect(sendMessages).not.toHaveBeenCalled();
  }
);

it.each(["lost", "superseded"])("offers recovery after a %s reset reply", async (reset) => {
  const { finishReset } = await composeDraft({ reset });
  fireEvent.click(screen.getByRole("button", { name: "Ny konversation" }));
  fireEvent.click(await screen.findByRole("button", { name: "Starta ny konversation" }));
  await finishReset();
  fireEvent.click(await screen.findByRole("button", { name: messages.flows_chat_recover_keep }));
  const next = await screen.findByRole("combobox", { name: "Fråga Flödesassistenten" });
  expect(next.textContent).toBe("Läs underlaget");
  expect(screen.getByRole("button", { name: "Ta bort Policy.pdf" })).toBeTruthy();
  expect(api.DELETE).not.toHaveBeenCalled();
  expect(sendMessages).not.toHaveBeenCalled();
});

it.each([
  "lost response",
  "retry",
  "discard",
  "another session",
  "saving settings",
  "settings reply",
  "waiting for upload"
])("recovers a draft when the conversation changes (%s)", async (scenario) => {
  const retry = scenario === "retry";
  const keep = scenario !== "discard";
  const waiting = scenario === "waiting for upload";
  const saving = scenario === "saving settings" || scenario === "settings reply";
  const draft = await composeDraft({ retry, waiting, saving });
  const { field, mode } = draft;
  if (waiting || saving) {
    if (waiting) {
      fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
      await screen.findByRole("button", { name: messages.chat_cancel_send });
    }
    await draft.refetch("session-2", scenario === "settings reply");
  } else {
    fireEvent.click(mode);
    fireEvent.click(await screen.findByRole("menuitemradio", { name: /Redigera/ }));
    if (retry) {
      fireEvent.click(await screen.findByRole("button", { name: messages.flows_chat_mode_retry }));
    }
  }

  const bring = await screen.findByRole("button", { name: messages.flows_chat_recover_keep });
  await waitFor(() => expect(document.activeElement).toBe(bring));
  if (scenario === "another session") {
    await draft.refetch("session-3");
    expect(bring.isConnected).toBe(true);
  }
  fireEvent.keyDown(bring, { key: "Escape" });
  expect(field.isConnected).toBe(false);
  const scope = `eneo:chat-draft:tenant-1.user-1|${waiting ? "ask:" : ""}assistant:assistant-chat:`;
  window.dispatchEvent(new Event("pagehide"));
  expect(sessionStorage.getItem(scope + "old")).toBe("Läs underlaget");
  expect(sessionStorage.getItem(scope + "session-2")).toBeNull();
  expect(sessionStorage.getItem(scope + "session-3")).toBeNull();
  expect(api.DELETE).not.toHaveBeenCalled();
  expect(sendMessages).not.toHaveBeenCalled();
  fireEvent.click(
    keep ? bring : screen.getByRole("button", { name: messages.flows_chat_recover_discard })
  );
  const chat = draft.current();
  await screen.findByRole("button", { name: chat.editing ? "Läge: Redigera" : "Läge: Fråga" });
  window.dispatchEvent(new Event("pagehide"));
  expect(sessionStorage.getItem(scope + chat.session_id)).toBe(keep ? "Läs underlaget" : null);
  const ask = waiting || !chat.editing;
  const composer = screen.getByRole("combobox", {
    name: ask ? "Fråga Flödesassistenten" : messages.flows_chat_composer_label_edit
  });
  expect(composer.textContent).toBe(keep ? "Läs underlaget" : "");
  if (keep) {
    expect(screen.getByRole("button", { name: "Ta bort Policy.pdf" })).toBeTruthy();
    expect(api.DELETE).not.toHaveBeenCalled();
  } else {
    expect(screen.queryByRole("button", { name: "Ta bort Policy.pdf" })).toBeNull();
    expect(api.DELETE).toHaveBeenCalledExactlyOnceWith("/api/v1/files/{id}/", {
      params: { path: { id: "file-1" } }
    });
  }
  expect(api.PATCH).toHaveBeenCalledTimes(saving || waiting ? 0 : 1);
  expect(api.POST.mock.calls.filter(([path]) => path === "/api/v1/files/")).toHaveLength(1);
  expect(sendMessages).not.toHaveBeenCalled();
});
