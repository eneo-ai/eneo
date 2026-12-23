import { EneoError, type EneoErrorCode } from "@eneo/eneo-js";
import { isHttpError, isRedirect } from "@sveltejs/kit";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { toAppError } from "$lib/core/errors/toAppError";
import { load as loadSpace } from "./spaces/[spaceId]/chat/+page";
import { load as loadGroupEditor } from "./spaces/[spaceId]/group-chats/[groupChatId]/edit/+page";
import { load as loadDashboard } from "./dashboard/[assistantId]/[[sessionId]]/+page";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function fixture(hasSession = true) {
  const partner = { id: "assistant-1", type: "assistant", is_help_assistant: false };
  const conversation = { id: "session-1", name: "Saved conversation", messages: [] };
  const history = {
    items: [{ id: conversation.id, name: conversation.name }],
    count: 1,
    total_count: 2,
    next_cursor: "next-page"
  };
  const getPartner = vi.fn(async () => partner);
  const getSession = vi.fn(async () => conversation);
  const listSessions = vi.fn(async () => history);
  const getGroup = vi.fn(async () => ({ ...partner, type: "group-chat" }));
  const currentSpace = { default_assistant: { ...partner, permissions: ["read"] } };
  const input = {
    parent: async () => ({
      eneo: {
        assistants: { get: getPartner, getSession },
        conversations: { get: getSession, list: listSessions },
        groupChats: { get: getGroup }
      },
      currentSpace
    }),
    params: {
      spaceId: "space-1",
      assistantId: partner.id,
      sessionId: hasSession ? conversation.id : undefined
    },
    url: new URL(
      `https://eneo.example/spaces/space-1/chat?type=assistant&id=${partner.id}${hasSession ? `&session_id=${conversation.id}` : ""}`
    )
  };
  return {
    input,
    partner,
    conversation,
    history,
    currentSpace,
    getPartner,
    getSession,
    listSessions,
    getGroup
  };
}

function groupFailure(status: number) {
  return new EneoError("Group chat unavailable", "RESPONSE", status, 0, undefined, {
    endpoint: "GET@/api/v1/group-chats/assistant-1/"
  });
}

const unhandledRejection = vi.fn();
beforeEach(() => {
  unhandledRejection.mockClear();
  process.on("unhandledRejection", unhandledRejection);
});
afterEach(async () => {
  try {
    // Rejections must stay observed even after the page load has already failed.
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(unhandledRejection).not.toHaveBeenCalled();
  } finally {
    process.off("unhandledRejection", unhandledRejection);
  }
});

describe.each([
  { name: "Space chat", load: loadSpace },
  { name: "Dashboard chat", load: loadDashboard }
])("$name loader", ({ load }) => {
  test("loads in parallel and returns settled conversation and history data", async () => {
    const data = fixture();
    const partner = deferred<typeof data.partner>();
    const session = deferred<typeof data.conversation>();
    const history = deferred<typeof data.history>();
    data.getPartner.mockReturnValue(partner.promise);
    data.getSession.mockReturnValue(session.promise);
    data.listSessions.mockReturnValue(history.promise);

    const result = load(data.input as never);
    await vi.waitFor(() => {
      expect(data.getPartner).toHaveBeenCalledOnce();
      expect(data.getSession).toHaveBeenCalledOnce();
      expect(data.listSessions).toHaveBeenCalledOnce();
    });

    partner.resolve(data.partner);
    history.resolve(data.history);
    session.resolve(data.conversation);
    expect(await result).toMatchObject({
      chatPartner: data.partner,
      initialConversation: data.conversation,
      initialHistory: data.history,
      missingConversation: false
    });
  });

  test("opens a new conversation without a session lookup", async () => {
    const data = fixture(false);
    expect(await load(data.input as never)).toMatchObject({
      initialConversation: null,
      initialHistory: data.history,
      missingConversation: false
    });
    expect(data.getSession).not.toHaveBeenCalled();
  });

  function conversationFailure(status: number, code: EneoErrorCode = 0) {
    return new EneoError(
      "Conversation unavailable",
      "RESPONSE",
      status,
      code,
      undefined,
      { endpoint: "GET@/api/v1/conversations/session-1/" },
      new Headers({ "x-trace-id": "0af7651916cd43dd8448eb211c80319c" })
    );
  }

  test("opens a missing conversation as an empty chat with a notice", async () => {
    const data = fixture();
    data.getSession.mockRejectedValue(conversationFailure(404, 9000));

    expect(await load(data.input as never)).toMatchObject({
      chatPartner: data.partner,
      initialConversation: null,
      initialHistory: data.history,
      missingConversation: true
    });

    // A stale URL does not prevent the next valid page load from succeeding.
    data.getSession.mockResolvedValue(data.conversation);
    expect(await load(data.input as never)).toMatchObject({
      initialConversation: data.conversation,
      missingConversation: false
    });
  });

  test.each([403, 410])(
    "answers a refused conversation (%i) with the backend's status",
    async (status) => {
      const data = fixture();
      const failure = conversationFailure(status);
      data.getSession.mockRejectedValue(failure);

      const thrown = await Promise.resolve(load(data.input as never)).then(
        () => null,
        (error: unknown) => error
      );
      expect(isHttpError(thrown, status)).toBe(true);
      expect(isHttpError(thrown) && thrown.body).toEqual(
        toAppError(failure, { status: 500, message: "Internal Error" })
      );
      expect(isHttpError(thrown) && thrown.body).toMatchObject({
        status,
        traceId: "0af7651916cd43dd8448eb211c80319c"
      });
    }
  );

  test("preserves a backend failure (500) for SvelteKit's unexpected-error handling", async () => {
    const data = fixture();
    const failure = conversationFailure(500);
    data.getSession.mockRejectedValue(failure);

    await expect(load(data.input as never)).rejects.toBe(failure);
    expect(toAppError(failure, { status: 500, message: "Internal Error" })).toMatchObject({
      status: 500,
      traceId: "0af7651916cd43dd8448eb211c80319c"
    });
  });

  test("routes a network failure through the page load", async () => {
    const data = fixture();
    const failure = new TypeError("fetch failed");
    data.getSession.mockRejectedValue(failure);
    await expect(load(data.input as never)).rejects.toBe(failure);
  });

  test("reports a history failure instead of returning an Error as history data", async () => {
    const data = fixture();
    const failure = new Error("history unavailable");
    data.listSessions.mockRejectedValue(failure);
    await expect(load(data.input as never)).rejects.toBe(failure);
  });

  test.each(["session", "history", "partner"] as const)(
    "observes an early %s failure and later failures from the other requests",
    async (first) => {
      const data = fixture();
      const partner = deferred<typeof data.partner>();
      const session = deferred<typeof data.conversation>();
      const history = deferred<typeof data.history>();
      data.getPartner.mockReturnValue(partner.promise);
      data.getSession.mockReturnValue(session.promise);
      data.listSessions.mockReturnValue(history.promise);

      const requests = { partner, session, history };
      const failure = new Error(`${first} unavailable`);
      const result = expect(load(data.input as never)).rejects.toBe(failure);
      await vi.waitFor(() => expect(data.getSession).toHaveBeenCalledOnce());
      requests[first].reject(failure);

      // Give Node an event-loop turn while the other two requests are pending.
      await new Promise((resolve) => setTimeout(resolve, 0));
      for (const [name, request] of Object.entries(requests)) {
        if (name !== first) request.reject(new Error(`${name} also unavailable`));
      }
      await result;
    }
  );
});

describe("Group chat editor", () => {
  function editorInput(getGroup: () => Promise<unknown>, getAssistant: () => Promise<unknown>) {
    return {
      parent: async () => ({
        eneo: { groupChats: { get: getGroup }, assistants: { get: getAssistant } }
      }),
      params: { spaceId: "space-1", groupChatId: "group-1" }
    } as unknown as Parameters<typeof loadGroupEditor>[0];
  }

  test("loads the group chat", async () => {
    const group = { id: "group-1", type: "group-chat" };
    const getAssistant = vi.fn(async () => ({ id: "group-1" }));
    expect(await loadGroupEditor(editorInput(async () => group, getAssistant))).toEqual({
      groupChat: group
    });
    expect(getAssistant).not.toHaveBeenCalled();
  });

  test("opens the settings of the assistant that took over a missing group's id", async () => {
    const outcome = await Promise.resolve(
      loadGroupEditor(
        editorInput(
          () => Promise.reject(groupFailure(404)),
          async () => ({ id: "group-1" })
        )
      )
    ).catch((error: unknown) => error);
    expect(outcome).toMatchObject({
      status: 307,
      location: "/spaces/space-1/assistants/group-1/edit"
    });
  });

  test("answers a missing group chat without an assistant with the group chat's failure", async () => {
    const failure = groupFailure(404);
    await expect(
      loadGroupEditor(
        editorInput(
          () => Promise.reject(failure),
          () => Promise.reject(groupFailure(404))
        )
      )
    ).rejects.toBe(failure);
  });
});

describe("Space chat access", () => {
  test("does not request conversations without personal-chat read access", async () => {
    const data = fixture();
    data.input.url.searchParams.delete("type");
    data.currentSpace.default_assistant.permissions = [];

    expect(await loadSpace(data.input as never)).toMatchObject({
      accessDenied: true,
      initialConversation: null,
      missingConversation: false,
      initialHistory: { items: [], count: 0, total_count: 0, next_cursor: null }
    });
    expect(data.getSession).not.toHaveBeenCalled();
    expect(data.listSessions).not.toHaveBeenCalled();
  });

  test("still loads group-chat conversations", async () => {
    const data = fixture();
    data.input.url.searchParams.set("type", "group-chat");

    expect(await loadSpace(data.input as never)).toMatchObject({
      chatPartner: { type: "group-chat" },
      initialConversation: data.conversation,
      initialHistory: data.history
    });
    expect(data.getGroup).toHaveBeenCalledOnce();
    expect(data.getPartner).not.toHaveBeenCalled();
  });

  test("opens a saved group-chat link as the assistant that took over the group's id", async () => {
    const data = fixture();
    data.input.url.searchParams.set("type", "group-chat");
    data.getGroup.mockRejectedValue(groupFailure(404));

    const outcome = await Promise.resolve(loadSpace(data.input as never)).catch(
      (error: unknown) => error
    );
    expect(isRedirect(outcome) && outcome.location).toBe(
      "/spaces/space-1/chat?type=assistant&id=assistant-1&session_id=session-1"
    );
    expect(data.getPartner).toHaveBeenCalledExactlyOnceWith({ id: "assistant-1" });
    expect(data.listSessions).not.toHaveBeenCalled();
  });

  test("answers a missing group chat without an assistant with the group chat's failure", async () => {
    const data = fixture();
    data.input.url.searchParams.set("type", "group-chat");
    const failure = groupFailure(404);
    data.getGroup.mockRejectedValue(failure);
    data.getPartner.mockRejectedValue(groupFailure(404));

    await expect(loadSpace(data.input as never)).rejects.toBe(failure);
  });

  test("answers a refused group chat without looking for an assistant", async () => {
    const data = fixture();
    data.input.url.searchParams.set("type", "group-chat");
    const failure = groupFailure(403);
    data.getGroup.mockRejectedValue(failure);

    await expect(loadSpace(data.input as never)).rejects.toBe(failure);
    expect(data.getPartner).not.toHaveBeenCalled();
  });

  test("still refuses to open a help assistant as a chat", async () => {
    const data = fixture();
    data.partner.is_help_assistant = true;
    const failure = await Promise.resolve(loadSpace(data.input as never)).catch(
      (error: unknown) => error
    );
    expect(isHttpError(failure, 404)).toBe(true);
  });
});
