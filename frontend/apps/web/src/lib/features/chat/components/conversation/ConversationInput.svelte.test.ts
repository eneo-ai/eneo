import "../../../../../app.css";
import { EneoError } from "@eneo/eneo-js";
import { get, type Writable } from "svelte/store";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";

type Attached = { id: string; status: "completed"; fileRef: { id: string } };

const mocks = vi.hoisted(() => ({
  askQuestion: vi.fn(),
  attachments: undefined as unknown as Writable<Attached[]>
}));

vi.mock("$lib/core/AppContext", () => ({
  getAppContext: () => ({
    tenant: { id: "tenant" },
    user: { id: "user", hasPermission: () => true }
  })
}));
vi.mock("$lib/features/spaces/SpacesManager", () => ({ getSpacesManager: () => undefined }));
vi.mock("$lib/features/attachments/AttachmentManager", async () => {
  const { readable, writable } = await import("svelte/store");
  mocks.attachments = writable([]);
  return {
    UploadsNotReadyError: class extends Error {},
    getAttachmentManager: () => ({
      state: {
        attachments: mocks.attachments,
        uploadError: readable(null),
        attachmentRules: readable({ acceptString: "" })
      },
      queueValidUploads: vi.fn(),
      clearUploadError: vi.fn(),
      removeUploads: vi.fn(),
      awaitUploads: vi.fn()
    })
  };
});
vi.mock("../../ChatService.svelte", () => ({
  getChatService: () => ({
    partner: { type: "assistant", id: "assistant", tools: { assistants: [] } },
    currentConversation: { id: null, messages: [] },
    composerSuggestion: null,
    hasCompletionModel: true,
    hasDelegatedTools: false,
    willExceedContext: false,
    requestPreflight: vi.fn(),
    askQuestion: Object.assign(mocks.askQuestion, { isLoading: false })
  })
}));

import ConversationInput from "./ConversationInput.svelte";

const file: Attached = { id: "attached", status: "completed", fileRef: { id: "file" } };

const tooLong = () =>
  new EneoError(
    "Backend text",
    "RESPONSE",
    400,
    9041,
    { code: "provider_context_window_exceeded" },
    { endpoint: "POST /", params: {}, method: "POST" } as never
  );

const notice = () => page.getByRole("alert");

async function send() {
  await userEvent.click(page.getByRole("button", { name: m.submit_your_question() }));
}

describe("ConversationInput, when a question was too long for the model", () => {
  beforeEach(() => {
    mocks.askQuestion.mockReset();
    mocks.askQuestion.mockRejectedValue(tooLong());
    mocks.attachments.set([]);
  });

  it("says so until the question is changed", async () => {
    const { container } = render(ConversationInput, { scrollToBottom: () => {} });
    const input = container.querySelector<HTMLElement>("[contenteditable]")!;
    await userEvent.type(input, "Vad kostar det?");

    await send();

    await expect.element(notice()).toHaveTextContent(m.context_window_input_preserved());
    expect(input.textContent).toBe("Vad kostar det?");

    await userEvent.type(input, " Kort svar");

    await expect.element(notice()).not.toBeInTheDocument();
  });

  it("says so until the file is removed, when nothing but a file was sent", async () => {
    mocks.attachments.set([file]);
    render(ConversationInput, { scrollToBottom: () => {} });

    await send();

    await expect.element(notice()).toHaveTextContent(m.context_window_input_preserved());
    expect(get(mocks.attachments)).toEqual([file]);

    mocks.attachments.set([]);

    await expect.element(notice()).not.toBeInTheDocument();
  });
});
