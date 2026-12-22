// @vitest-environment jsdom
// A slide of a presentation as what a question is about: what the composer
// says about it, and which version the question names once it goes.
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { loadPreview } from "@/features/workspace/preview/load-preview";
import type { ChatPartner, EneoUIMessage } from "@/lib/chat/types";
import { renderInApp } from "@/test/render";
import { ChatView, type ActivityState } from "./chat-view";

const probe = vi.hoisted(() => ({
  sent: [] as string[],
  /** The room the conversation and the panel share; null leaves no room beside it. */
  width: 1400 as number | null,
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn(), dismiss: vi.fn() },
  /** What saving a version answers with: the new version's id, or a failure. */
  save: null as null | ((fileId: string, content: string) => Promise<string>)
}));

const deckId = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b";
const savedId = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d";
const deck = {
  id: deckId,
  name: "Demo.pptx",
  mimetype: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  size: 100,
  created_at: "2026-10-01T10:00:00Z"
};

vi.mock("@/lib/chat/transport", () => ({
  createChatTransport: () => ({
    sendMessages: async ({ messages }: { messages: EneoUIMessage[] }) => {
      const text = messages.at(-1)?.parts.find((part) => part.type === "text");
      probe.sent.push(text?.type === "text" ? text.text : "");
      return new ReadableStream({
        start(controller) {
          controller.enqueue({ type: "start", messageId: "live-1" });
        }
      });
    },
    reconnectToStream: async () => null
  })
}));
vi.mock("@/lib/api/browser", () => ({
  browserApi: {
    GET: vi.fn(async () => ({ data: undefined, response: new Response() })),
    POST: vi.fn(
      async (
        path: string,
        init?: { params?: { path?: { file_id?: string } }; body?: { content?: string } }
      ) => {
        if (!path.endsWith("/versions/")) return { data: { name: "t" }, response: new Response() };
        const id = await probe.save!(init!.params!.path!.file_id!, init!.body!.content!);
        return {
          data: { ...deck, id, revises_file_id: init!.params!.path!.file_id },
          response: new Response()
        };
      }
    ),
    PUT: vi.fn(),
    DELETE: vi.fn(),
    PATCH: vi.fn()
  }
}));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/lib/toast", () => ({ toast: probe.toast }));
// jsdom lays nothing out: the room beside the conversation is what the test says.
vi.mock("@/lib/hooks/use-element-width", () => ({
  useElementWidth: (_: unknown, select?: (width: number) => unknown) =>
    probe.width === null ? null : select ? select(probe.width) : probe.width
}));
vi.mock("@/features/files/signed-original-url", () => ({
  signedOriginalUrl: (_: unknown, id: string) => Promise.resolve(`/signed/${id}`)
}));
vi.mock("@/features/workspace/preview/load-preview", () => ({
  loadPreview: vi.fn(),
  PreviewTooLargeError: class extends Error {}
}));

await import("./side-panel/file-panel");

// The field's editor scrolls to its caret; jsdom gives a range no boxes.
Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();

afterEach(cleanup);
beforeEach(() => {
  probe.sent = [];
  // A draft left in the composer by one test is not the next one's.
  sessionStorage.clear();
  localStorage.clear();
  probe.width = 1400;
  probe.toast.error.mockReset();
  probe.save = null;
  vi.mocked(loadPreview).mockResolvedValue({
    kind: "pptx",
    bytes: new ArrayBuffer(0),
    text: JSON.stringify({
      schema: 1,
      template_version: "eneo-v1",
      layout_names: { "1.1": "Rubrik", "1.2": "Rubrik och innehåll", "1.3": "Två innehållsdelar" },
      slides: [
        { id: "one", layout: "1.1", fields: [{ slot: 0, text: "Start" }] },
        { id: "two", layout: "1.1", fields: [{ slot: 0, text: "Nästa steg" }] }
      ]
    }),
    images: {}
  });
});

const partner: ChatPartner = { type: "assistant", id: "assistant-1", name: "Assistenten" };
const history: EneoUIMessage[] = [
  { id: "q0", role: "user", parts: [{ type: "text", text: "Gör en presentation" }] },
  {
    id: "a0",
    role: "assistant",
    parts: [{ type: "text", text: "Här är den.", state: "done" }],
    metadata: {
      feedback: null,
      createdAt: "2026-10-01T10:00:00Z",
      generatedFiles: [deck]
    } as never
  }
];

function Harness() {
  const [activity, setActivity] = useState<ActivityState | null>(null);
  return (
    <ChatView
      partner={partner}
      initialMessages={history}
      initialSessionId="session-1"
      activity={activity}
      onActivityChange={setActivity}
    />
  );
}

/** Opens the presentation beside the conversation and makes its title what the question is about. */
async function askAboutTitle() {
  renderInApp(<Harness />);
  const answer = screen
    .getAllByRole("article")
    .find((article) => article.textContent?.includes("Här är den."))!;
  fireEvent.click(within(answer).getAllByRole("button", { name: /Demo/ })[0]!);
  fireEvent.click(await screen.findByRole("button", { name: "Be om ändring: Fält 1" }));
  return screen.findByRole("group", { name: "Citat" });
}

async function retitle(title: string) {
  fireEvent.click(screen.getByRole("button", { name: "Fält 1 Start" }));
  const textbox = await screen.findByRole("textbox", { name: "Fält 1" });
  await act(async () => {
    textbox.querySelector("p")!.textContent = title;
  });
}

function ask(question: string) {
  fireEvent.change(screen.getByRole("textbox", { name: /^Fråga / }), {
    target: { value: question }
  });
  fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
}

it("names the slide and the part in the composer, and keeps them when another slide is shown", async () => {
  const card = await askAboutTitle();
  expect(within(card).getByText("Bild 1 · Start · Rubrik")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Nästa bild" }));
  await screen.findByText("Din nästa fråga gäller bild 1, inte bilden som visas.");
  expect(within(card).getByText("Bild 1 · Start · Rubrik")).toBeTruthy();

  // The place in the composer goes back to the slide the question is about.
  fireEvent.click(
    within(card).getByRole("button", { name: "Visa Bild 1 · Start · Rubrik i presentationen" })
  );
  expect(await screen.findByText("Med i din nästa fråga")).toBeTruthy();
});

it("sends a question asked right after an edit with the version that holds the edit", async () => {
  probe.save = async () => savedId;
  const card = await askAboutTitle();
  await retitle("Ny rubrik");
  // The composer follows the edit before it is saved.
  await within(card).findByText("Bild 1 · Ny rubrik · Rubrik");

  ask("Korta ner");
  await waitFor(() => expect(probe.sent).toHaveLength(1));
  expect(probe.sent[0]).toBe(
    `> Ny rubrik\n> (Demo.pptx, file ${savedId}; slide one, slot 0)\n\nKorta ner`
  );
});

it("holds the question back when the edit cannot be saved, with the draft and the slide kept", async () => {
  probe.save = async () => {
    throw new Error("Tjänsten svarar inte");
  };
  const card = await askAboutTitle();
  await retitle("Ny rubrik");
  await within(card).findByText("Bild 1 · Ny rubrik · Rubrik");

  ask("Korta ner");
  await waitFor(() =>
    expect(probe.toast.error).toHaveBeenCalledWith(expect.stringMatching(/^Frågan skickades inte/))
  );
  expect(probe.sent).toEqual([]);
  expect((screen.getByRole("textbox", { name: /^Fråga / }) as HTMLTextAreaElement).value).toBe(
    "Korta ner"
  );
  expect(
    within(screen.getByRole("group", { name: "Citat" })).getByText("Bild 1 · Ny rubrik · Rubrik")
  ).toBeTruthy();
});

it("gives way to the composer where the panel covers it, and opens the slide again from there", async () => {
  probe.width = null;
  const card = await askAboutTitle();
  // The presentation is closed: the composer still says which slide and part.
  expect(screen.queryByRole("button", { name: "Nästa bild" })).toBeNull();
  const place = within(card).getByRole("button", {
    name: "Visa Bild 1 · Start · Rubrik i presentationen"
  });

  fireEvent.click(place);
  expect(await screen.findByText("Med i din nästa fråga")).toBeTruthy();
});

it("turns a layout picked on a slide into a question about that slide, for the reader to send", async () => {
  renderInApp(<Harness />);
  const answer = screen
    .getAllByRole("article")
    .find((article) => article.textContent?.includes("Här är den."))!;
  fireEvent.click(within(answer).getAllByRole("button", { name: /Demo/ })[0]!);
  const composer = () => screen.getByRole("textbox", { name: /^Fråga / }) as HTMLTextAreaElement;
  const pick = async (name: string) => {
    fireEvent.click(await screen.findByRole("button", { name: "Bildlayout: Rubrik" }));
    fireEvent.click(await screen.findByRole("menuitem", { name }));
  };

  await pick("Två innehållsdelar");
  await waitFor(() =>
    expect(composer().value).toBe('Byt layout på bilden till "Två innehållsdelar".')
  );
  const card = screen.getByRole("group", { name: "Citat" });
  expect(within(card).getByText("Bild 1 · Start")).toBeTruthy();
  // Nothing is sent until the reader sends it.
  expect(probe.sent).toEqual([]);

  // Another pick takes the place of the first, which was left as it was.
  await pick("Rubrik och innehåll");
  await waitFor(() =>
    expect(composer().value).toBe('Byt layout på bilden till "Rubrik och innehåll".')
  );

  fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
  await waitFor(() => expect(probe.sent).toHaveLength(1));
  expect(probe.sent[0]).toBe(
    `> Start\n> (Demo.pptx, file ${deckId}; slide one)\n\nByt layout på bilden till "Rubrik och innehåll".`
  );
});
