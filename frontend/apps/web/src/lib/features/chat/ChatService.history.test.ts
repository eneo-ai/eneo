import { beforeEach, describe, expect, it, vi } from "vitest";
import { ChatService, type ChatPartner } from "./ChatService.svelte";

const showError = vi.hoisted(() => vi.fn());
vi.mock("$lib/core/errors", async (importOriginal) => ({
  ...(await importOriginal<typeof import("$lib/core/errors")>()),
  toastError: showError
}));
vi.mock("$lib/core/constants", async (importOriginal) => ({
  ...(await importOriginal<typeof import("$lib/core/constants")>()),
  PAGINATION: { PAGE_SIZE: 2 }
}));

type Request = { pagination: { cursor?: number; limit?: number } };

/** A server with conversations 1 to `count`, newest first. */
function server(count: number) {
  let stored = Array.from({ length: count }, (_, i) => ({
    id: count - i,
    name: `No ${count - i}`
  }));
  const page = ({ cursor = Infinity, limit = 2 }: Request["pagination"] = {}) => {
    const rest = stored.filter(({ id }) => id <= cursor);
    return {
      items: rest.slice(0, limit).map(({ id, name }) => ({ id: String(id), name })),
      total_count: stored.length,
      next_cursor: rest[limit]?.id ?? null
    };
  };
  return {
    page,
    list: vi.fn(async ({ pagination }: Request): Promise<unknown> => page(pagination)),
    /** Another tab starts the next conversation. */
    startElsewhere: () => {
      stored = [{ id: stored[0].id + 1, name: "Elsewhere" }, ...stored];
    },
    delete: vi.fn(async ({ id }: { id: string }) => {
      stored = stored.filter((conversation) => String(conversation.id) !== id);
    }),
    rename: vi.fn(async ({ id }: { id: string }, { name }: { name: string }) => {
      stored = stored.map((c) => (String(c.id) === id ? { ...c, name } : c));
    })
  };
}

/** Holds back the server's next answer, with what the server has when it is asked. */
function holdNextAnswer(conversations: ReturnType<typeof server>) {
  let answer!: () => void;
  let fail!: () => void;
  conversations.list.mockImplementationOnce(({ pagination }) => {
    const asked = conversations.page(pagination);
    return new Promise((resolve, reject) => {
      answer = () => resolve(asked);
      fail = () => reject(new Error("offline"));
    });
  });
  return { answer: () => answer(), fail: () => fail() };
}

/** The next deletion takes effect on the server before its acknowledgement arrives. */
function holdDeletionReceipt(conversations: ReturnType<typeof server>) {
  let confirm!: () => void;
  const receipt = new Promise<void>((resolve) => (confirm = resolve));
  const deleteOnServer = conversations.delete.getMockImplementation()!;
  conversations.delete.mockImplementationOnce(async (conversation) => {
    await deleteOnServer(conversation);
    await receipt;
  });
  return confirm;
}

function open(conversations: ReturnType<typeof server>, id = "assistant-1") {
  return {
    eneo: { conversations } as never,
    chatPartner: { id, type: "assistant", tools: { assistants: [] } } as unknown as ChatPartner,
    initialHistory: conversations.page() as never
  };
}

/** A service whose conversations are opened when the test answers for each of them. */
function opening(conversations = server(3)) {
  const answers: Record<string, { answer: () => void; fail: () => void }> = {};
  const get = vi.fn(
    ({ id }: { id: string }) =>
      new Promise((resolve, reject) => {
        answers[id] = {
          answer: () => resolve({ id, name: `No ${id}`, messages: [] }),
          fail: () => reject(new Error("offline"))
        };
      })
  );
  const ask = vi.fn(() => new Promise<void>(() => {}));
  const eneo = { conversations: Object.assign(conversations, { get, ask }) } as never;
  return { answers, ask, conversations, chat: new ChatService({ ...open(conversations), eneo }) };
}

const ids = (chat: ChatService) => chat.loadedConversations.map(({ id }) => id).join(" ");
const settled = () => new Promise((resolve) => setTimeout(resolve));

beforeEach(() => {
  showError.mockClear();
});

describe("ChatService opening a conversation", () => {
  it.each([
    ["another assistant", ({ chat, conversations }) => chat.init(open(conversations, "a-2"))],
    ["a new conversation", ({ chat }) => chat.newConversation()],
    ["the conversation being deleted", ({ chat }) => chat.deleteConversation({ id: "2" })]
  ] as [string, (opened: ReturnType<typeof opening>) => unknown][])(
    "leaves the chat alone when it arrives after %s",
    async (_, change) => {
      const opened = opening();
      const asked = opened.chat.loadConversation({ id: "2" });
      await change(opened);
      opened.answers["2"].answer();

      expect(await asked).toBeUndefined();
      expect(opened.chat.currentConversation.id).toBe("");
    }
  );

  it("keeps the latest one that was asked for, whichever arrives last", async () => {
    const { chat, answers } = opening();
    const [first, latest] = ["2", "1"].map((id) => chat.loadConversation({ id }));
    answers["1"].answer();
    expect(await latest).toMatchObject({ id: "1" });
    answers["2"].answer();

    expect(await first).toBeUndefined();
    expect(chat.currentConversation.id).toBe("1");
  });

  it("keeps a question that was asked meanwhile where it was asked", async () => {
    const { chat, answers, ask } = opening();
    const asked = chat.loadConversation({ id: "2" });
    void chat.askQuestion("Vad kostar bygglovet?");
    answers["2"].answer();
    await asked;

    expect(ask).toHaveBeenCalledOnce();
    expect(chat.currentConversation.id).toBe("");
    expect(chat.currentConversation.messages).toHaveLength(1);
  });

  it.each([
    ["the one that was open", "3"],
    ["another one", "1"]
  ])("opens although %s is deleted meanwhile", async (_, deleted) => {
    const { chat, answers, conversations } = opening();
    chat.init({
      ...open(conversations),
      initialConversation: { id: "3", name: "No 3", messages: [] }
    });
    const asked = chat.loadConversation({ id: "2" });
    await chat.deleteConversation({ id: deleted });
    answers["2"].answer();

    expect(await asked).toMatchObject({ id: "2" });
    expect(chat.currentConversation.id).toBe("2");
  });

  it("reports that it could not be opened only while it is still wanted", async () => {
    const { chat, answers } = opening();
    const left = chat.loadConversation({ id: "2" });
    chat.newConversation();
    answers["2"].fail();
    await left;
    expect(showError).not.toHaveBeenCalled();

    const wanted = chat.loadConversation({ id: "2" });
    answers["2"].fail();
    await wanted;
    expect(showError).toHaveBeenCalledOnce();
  });
});

describe("ChatService loading more of the history", () => {
  it("asks for one page at a time, however often it is asked", async () => {
    const conversations = server(5);
    const chat = new ChatService(open(conversations));

    await Promise.all([chat.loadMoreConversations(), chat.loadMoreConversations()]);

    expect(conversations.list).toHaveBeenCalledOnce();
    expect(ids(chat)).toBe("5 4 3 2");
    expect(chat.hasMoreConversations).toBe(true);

    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("5 4 3 2 1");
    expect(chat.hasMoreConversations).toBe(false);
  });

  it("is under way until the page has arrived", async () => {
    const conversations = server(3);
    const held = holdNextAnswer(conversations);
    const chat = new ChatService(open(conversations));

    const more = chat.loadMoreConversations();
    expect(chat.loadingMoreConversations).toBe(true);
    await settled();
    held.answer();
    await more;

    expect(chat.loadingMoreConversations).toBe(false);
  });

  it("says that a page could not be loaded, and loads it the next time", async () => {
    const conversations = server(3);
    const held = holdNextAnswer(conversations);
    const chat = new ChatService(open(conversations));

    const more = chat.loadMoreConversations();
    await settled();
    held.fail();
    await more;
    expect(showError).toHaveBeenCalledOnce();
    expect(ids(chat)).toBe("3 2");
    expect(chat.loadingMoreConversations).toBe(false);

    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("3 2 1");
  });

  it("does not report a list that nobody asked to have read again", async () => {
    const conversations = server(3);
    const held = holdNextAnswer(conversations);
    const chat = new ChatService(open(conversations));

    const reload = chat.reloadHistory();
    held.fail();
    await reload;

    expect(showError).not.toHaveBeenCalled();
    expect(ids(chat)).toBe("3 2");
  });

  it("reads the list from the start when it could not be read again", async () => {
    const conversations = server(2);
    const chat = new ChatService(open(conversations));
    const held = holdNextAnswer(conversations);
    const reload = chat.reloadHistory();
    held.fail();
    await reload;
    expect(chat.hasMoreConversations).toBe(true);

    // The answers since then have made the first page another one.
    conversations.list.mockImplementation(server(4).list);
    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("4 3 2 1");
    expect(chat.hasMoreConversations).toBe(false);
  });

  it("keeps as many as are shown when it is read again", async () => {
    const conversations = server(5);
    const chat = new ChatService(open(conversations));
    await chat.loadMoreConversations();
    conversations.startElsewhere();

    await chat.reloadHistory();

    expect(ids(chat)).toBe("6 5 4 3");
    expect(chat.totalConversations).toBe(6);
    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("6 5 4 3 2 1");
  });

  it("shows a conversation once that is on two pages", async () => {
    const conversations = server(5);
    const chat = new ChatService(open(conversations));
    // The server goes on from a time, which the last one shown shares with the next.
    conversations.list.mockResolvedValueOnce({
      items: [{ id: "4" }, { id: "3" }],
      total_count: 5,
      next_cursor: 2
    });
    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("5 4 3");
    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("5 4 3 2 1");
  });

  it("counts a new conversation elsewhere on the very next page and includes it at the end", async () => {
    const conversations = server(5);
    const chat = new ChatService(open(conversations));
    conversations.startElsewhere();

    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("5 4 3 2");
    expect(chat.totalConversations).toBe(6);
    expect(chat.hasMoreConversations).toBe(true);

    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("6 5 4 3 2 1");
    expect(chat.hasMoreConversations).toBe(false);
    expect(conversations.list).toHaveBeenCalledTimes(2);
  });

  it("replaces a deleted row even when a new one elsewhere leaves the same total", async () => {
    const conversations = server(3);
    const chat = new ChatService(open(conversations));
    conversations.startElsewhere();
    await conversations.delete({ id: "3" });

    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("4 2 1");
    expect(chat.totalConversations).toBe(3);
    expect(chat.hasMoreConversations).toBe(false);
  });

  it.each([
    ["an earlier row disappears", "5", "4 3 2 1"],
    ["the end comes sooner than expected", "1", "5 4 3 2"]
  ])("finishes with the server's rows when %s", async (_, removed, expected) => {
    const conversations = server(5);
    const chat = new ChatService(open(conversations));
    await conversations.delete({ id: removed });

    await chat.loadMoreConversations();
    expect(ids(chat)).toBe(expected);
    expect(chat.totalConversations).toBe(4);
    expect(chat.hasMoreConversations).toBe(false);
  });

  it("keeps going if the expected last page no longer fits", async () => {
    const conversations = server(3);
    const chat = new ChatService(open(conversations));
    conversations.startElsewhere();
    conversations.startElsewhere();

    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("5 4 3 2");
    expect(chat.totalConversations).toBe(5);
    expect(chat.hasMoreConversations).toBe(true);
    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("5 4 3 2 1");
    expect(chat.hasMoreConversations).toBe(false);
  });

  it("adds one page to a list that is being read again", async () => {
    const conversations = server(5);
    const held = holdNextAnswer(conversations);
    const chat = new ChatService(open(conversations));

    const reload = chat.reloadHistory();
    const more = [chat.loadMoreConversations(), chat.loadMoreConversations()];
    held.answer();
    await Promise.all([reload, ...more]);

    expect(ids(chat)).toBe("5 4 3 2");
    expect(chat.loadingMoreConversations).toBe(false);
  });

  it("keeps an assistant's page out of the list of the one opened instead", async () => {
    const [first, second] = [server(5), server(3)];
    const [left, opened] = [holdNextAnswer(first), holdNextAnswer(second)];
    const chat = new ChatService(open(first));

    void chat.loadMoreConversations();
    await settled();
    chat.init(open(second, "assistant-2"));
    expect(chat.loadingMoreConversations).toBe(false);

    // The client is the one the chat was created with, so point it at the opened assistant's list.
    first.list.mockImplementation(second.list);
    const more = chat.loadMoreConversations();
    await settled();
    left.answer();
    await settled();
    expect(ids(chat)).toBe("3 2");
    expect(chat.loadingMoreConversations).toBe(true);

    opened.answer();
    await more;
    expect(ids(chat)).toBe("3 2 1");
    expect(chat.loadingMoreConversations).toBe(false);
  });
});

describe("ChatService deleting from the history", () => {
  it("offers nothing more once the whole list is shown", async () => {
    const chat = new ChatService(open(server(2)));

    await chat.deleteConversation({ id: "1" });

    expect(ids(chat)).toBe("2");
    expect(chat.totalConversations).toBe(1);
    expect(chat.hasMoreConversations).toBe(false);
  });

  it("goes on with the next page, also when all that was shown is deleted", async () => {
    const chat = new ChatService(open(server(5)));

    await chat.deleteConversation({ id: "5" });
    await chat.deleteConversation({ id: "4" });
    expect(chat.totalConversations).toBe(3);
    expect(chat.hasMoreConversations).toBe(true);

    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("3 2");
    expect(chat.totalConversations).toBe(3);
  });

  it("changes nothing when the conversation could not be deleted", async () => {
    const conversations = server(3);
    const failure = new Error("offline");
    conversations.delete.mockRejectedValueOnce(failure);
    const chat = new ChatService({
      ...open(conversations),
      initialConversation: { id: "3", name: "No 3", messages: [] }
    });

    await expect(chat.deleteConversation({ id: "3" })).rejects.toBe(failure);

    expect(ids(chat)).toBe("3 2");
    expect(chat.totalConversations).toBe(3);
    expect(chat.currentConversation.id).toBe("3");
  });

  it("closes the conversation that was open, and no other", async () => {
    const chat = new ChatService({
      ...open(server(3)),
      initialConversation: { id: "3", name: "No 3", messages: [] }
    });

    await chat.deleteConversation({ id: "2" });
    expect(chat.currentConversation.id).toBe("3");

    await chat.deleteConversation({ id: "3" });
    expect(chat.currentConversation.id).toBe("");
  });

  it.each([
    ["the list read again", (chat: ChatService) => chat.reloadHistory(), "5 4"],
    ["a further page", (chat: ChatService) => chat.loadMoreConversations(), "5 4 2 1"]
  ])("is not undone by %s from before it", async (_, ask, shown) => {
    const conversations = server(5);
    const held = holdNextAnswer(conversations);
    const chat = new ChatService(open(conversations));

    const asked = ask(chat);
    await settled();
    // From another tab's list, or a page this one is about to show.
    await chat.deleteConversation({ id: "3" });
    held.answer();
    await asked;

    expect(ids(chat)).toBe(shown);
    expect(chat.totalConversations).toBe(4);
  });

  it.each([
    ["the last page", 3, "2 1", 2],
    ["a page with more after it", 5, "4 3 2", 4]
  ])("counts it once when %s comes before the server's answer to it", async (_, ...expected) => {
    const [count, shown, total] = expected;
    const conversations = server(count);
    const confirm = holdDeletionReceipt(conversations);
    const chat = new ChatService(open(conversations));

    const deletion = chat.deleteConversation({ id: String(count) });
    await chat.loadMoreConversations();
    confirm();
    await deletion;

    expect(ids(chat)).toBe(shown);
    expect(chat.totalConversations).toBe(total);
  });

  it("includes the new conversation when the last page beats the deletion acknowledgement", async () => {
    const conversations = server(3);
    const chat = new ChatService(open(conversations));
    conversations.startElsewhere();
    const confirm = holdDeletionReceipt(conversations);

    const deletion = chat.deleteConversation({ id: "3" });
    await chat.loadMoreConversations();
    confirm();
    await deletion;

    expect(ids(chat)).toBe("4 2 1");
    expect(chat.totalConversations).toBe(3);
    expect(chat.hasMoreConversations).toBe(false);
  });

  it("shows a page without waiting for the deletions that are under way", async () => {
    const conversations = server(6);
    const confirm: Record<string, () => void> = {};
    const deleteOnServer = conversations.delete.getMockImplementation()!;
    conversations.delete.mockImplementation(async (conversation) => {
      await deleteOnServer(conversation);
      await new Promise<void>((resolve) => (confirm[conversation.id] = resolve));
    });
    const chat = new ChatService(open(conversations));

    const deletions = [chat.deleteConversation({ id: "6" }), chat.deleteConversation({ id: "5" })];
    await chat.loadMoreConversations();
    expect(ids(chat)).toBe("6 5 4 3");
    confirm["5"]();
    confirm["6"]();
    await Promise.all(deletions);

    expect(ids(chat)).toBe("4 3");
    expect(chat.totalConversations).toBe(4);
    expect(chat.hasMoreConversations).toBe(true);
  });

  it("does not ask for a page again that came while a deletion failed", async () => {
    const conversations = server(5);
    let fail!: (error: Error) => void;
    conversations.delete.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)));
    const chat = new ChatService(open(conversations));

    const deletion = chat.deleteConversation({ id: "5" });
    const more = chat.loadMoreConversations();
    await settled();
    fail(new Error("offline"));
    await expect(deletion).rejects.toThrow("offline");
    await more;

    expect(ids(chat)).toBe("5 4 3 2");
    expect(chat.totalConversations).toBe(5);
    expect(conversations.list).toHaveBeenCalledOnce();
  });

  it("leaves the count of an assistant opened meanwhile alone", async () => {
    const conversations = server(2);
    let deleted!: () => void;
    conversations.delete.mockReturnValueOnce(new Promise((resolve) => (deleted = resolve)));
    const chat = new ChatService(open(conversations));

    const deletion = chat.deleteConversation({ id: "2" });
    chat.init({
      ...open(conversations, "assistant-2"),
      initialHistory: { items: [{ id: "8" }], count: 1, total_count: 1 } as never
    });
    deleted();
    await deletion;

    expect(ids(chat)).toBe("8");
    expect(chat.totalConversations).toBe(1);
  });

  it("does not hold back the history of an assistant opened meanwhile", async () => {
    const conversations = server(5);
    let deleted!: () => void;
    conversations.delete.mockReturnValueOnce(new Promise((resolve) => (deleted = resolve)));
    const chat = new ChatService(open(conversations));

    const deletion = chat.deleteConversation({ id: "5" });
    chat.init({
      ...open(conversations, "assistant-2"),
      initialHistory: { items: [{ id: "8" }], total_count: 2, next_cursor: 7 } as never
    });
    conversations.list.mockResolvedValueOnce({ items: [{ id: "8" }, { id: "7" }], total_count: 2 });
    const more = chat.loadMoreConversations();
    await settled();

    expect(ids(chat)).toBe("8 7");
    expect(chat.loadingMoreConversations).toBe(false);
    deleted();
    await Promise.all([deletion, more]);
    expect(chat.totalConversations).toBe(2);
  });

  it.each([
    ["a deletion", (chat: ChatService) => chat.deleteConversation({ id: "5" })],
    ["a new name", (chat: ChatService) => chat.renameConversation({ id: "5" }, "Avgifter")]
  ])("does not ask an assistant opened meanwhile for a page again after %s", async (_, change) => {
    const conversations = server(5);
    let changed!: () => void;
    const changing = new Promise<void>((resolve) => (changed = resolve));
    conversations.delete.mockReturnValueOnce(changing);
    conversations.rename.mockReturnValueOnce(changing);
    let answer!: (page: unknown) => void;
    conversations.list.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    const chat = new ChatService(open(conversations));

    const asked = change(chat);
    chat.init({
      ...open(conversations, "assistant-2"),
      initialHistory: { items: [{ id: "8" }], total_count: 2, next_cursor: 7 } as never
    });
    const more = chat.loadMoreConversations();
    await settled();
    changed();
    await asked;
    answer({ items: [{ id: "8" }, { id: "7" }], total_count: 2 });
    await more;

    expect(ids(chat)).toBe("8 7");
    expect(conversations.list).toHaveBeenCalledOnce();
  });

  it("is counted once also when its assistant has been left and opened again", async () => {
    const conversations = server(5);
    const confirm = holdDeletionReceipt(conversations);
    const before = open(conversations);
    const chat = new ChatService(before);

    const deletion = chat.deleteConversation({ id: "5" });
    chat.init(open(server(2), "assistant-2"));
    chat.init(before);
    const more = chat.loadMoreConversations();
    await settled();
    confirm();
    await Promise.all([deletion, more]);

    expect(ids(chat)).toBe("4 3 2");
    expect(chat.totalConversations).toBe(4);
  });
});

it("does not get a conversation's old name back from a list from before it was renamed", async () => {
  const conversations = server(2);
  const held = holdNextAnswer(conversations);
  const chat = new ChatService(open(conversations));

  const reload = chat.reloadHistory();
  await chat.renameConversation({ id: "2" }, "Avgifter 2027");
  held.answer();
  await reload;

  expect(chat.loadedConversations.map(({ name }) => name)).toEqual(["Avgifter 2027", "No 1"]);
});
