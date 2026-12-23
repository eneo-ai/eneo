// @vitest-environment jsdom
// A slide of a presentation as what a question is about: what the composer
// says about it, and which version the question names once it goes.
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from "vitest";
import { saveUrl } from "@/features/files/signed-file-url";
import { loadPreview } from "@/features/workspace/preview/load-preview";
import type { ChatPartner, EneoUIMessage } from "@/lib/chat/types";
import { renderInApp, testAppContext } from "@/test/render";
import { ChatView, type ActivityState } from "./chat-view";
import { queuePartnerUpdate } from "./partner-updates";

const probe = vi.hoisted(() => ({
  sent: [] as string[],
  /** The answer being written, for a test to add to and end. */
  live: null as null | ReadableStreamDefaultController<unknown>,
  /** The room the conversation and the panel share; null leaves no room beside it. */
  width: 1400 as number | null,
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn(), dismiss: vi.fn() },
  /** What saving a version answers with: the new version's id, or a failure. */
  save: null as null | ((fileId: string, content: string) => Promise<string>),
  /** Whether a save takes the place of the version it was made from. */
  replaces: false,
  /** Lets the upload of the attached file finish. */
  uploaded: null as null | (() => void),
  /** Fails the next question before its answer starts. */
  failSend: false,
  /** Lets a question that is to fail do so; null when it fails at once. */
  heldFailure: null as null | Promise<void>
}));

const deckId = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b";
const savedId = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d";
const uploadId = "2b3c4d5e-6f70-4b8c-9d0e-1f2a3b4c5d6e";
const originalId = "4d5e6f70-8192-4dae-9f10-3b4c5d6e7f80";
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
      if (probe.failSend) {
        probe.failSend = false;
        await probe.heldFailure;
        throw new Error("Tjänsten svarar inte");
      }
      probe.sent.push(text?.type === "text" ? text.text : "");
      return new ReadableStream({
        start(controller) {
          controller.enqueue({ type: "start", messageId: "live-1" });
          probe.live = controller;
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
        if (path === "/api/v1/files/") {
          await new Promise<void>((resolve) => (probe.uploaded = resolve));
          return { data: { id: uploadId }, response: new Response() };
        }
        if (!path.endsWith("/versions/")) return { data: { name: "t" }, response: new Response() };
        const id = await probe.save!(init!.params!.path!.file_id!, init!.body!.content!);
        return {
          data: {
            ...deck,
            id,
            revises_file_id: probe.replaces ? originalId : init!.params!.path!.file_id
          },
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
vi.mock("@/features/files/signed-file-url", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/features/files/signed-file-url")>()),
  saveUrl: vi.fn()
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
  probe.live = null;
  // A draft left in the composer by one test is not the next one's.
  sessionStorage.clear();
  localStorage.clear();
  probe.width = 1400;
  probe.toast.error.mockReset();
  probe.save = null;
  probe.replaces = false;
  probe.uploaded = null;
  probe.failSend = false;
  probe.heldFailure = null;
  vi.mocked(saveUrl).mockReset();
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
const report = {
  ...deck,
  id: "3c4d5e6f-7081-4c9d-8e0f-2a3b4c5d6e7f",
  name: "Rapport.docx",
  mimetype: "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
};
/** The conversation; where saves replace, the deck in it is the reader's own last save. */
const history = (): EneoUIMessage[] => [
  { id: "q0", role: "user", parts: [{ type: "text", text: "Gör en presentation" }] },
  {
    id: "a0",
    role: "assistant",
    parts: [{ type: "text", text: "Här är den.", state: "done" }],
    metadata: {
      feedback: null,
      createdAt: "2026-10-01T10:00:00Z",
      generatedFiles: probe.replaces
        ? [
            { ...deck, id: originalId, created_at: "2026-10-01T09:00:00Z" },
            { ...deck, revises_file_id: originalId },
            report
          ]
        : [deck, report]
    } as never
  }
];

function Harness() {
  const [activity, setActivity] = useState<ActivityState | null>(null);
  const [initialMessages] = useState(history);
  return (
    <ChatView
      partner={partner}
      initialMessages={initialMessages}
      initialSessionId="session-1"
      activity={activity}
      onActivityChange={setActivity}
    />
  );
}

/** The conversation, where a PDF can be attached. */
const renderChat = () =>
  renderInApp(<Harness />, {
    appContext: testAppContext({
      limits: {
        attachments: {
          formats: [
            { mimetype: "application/pdf", extensions: [".pdf"], size: 1_000_000, vision: false }
          ]
        } as never
      }
    })
  });

/** Opens the presentation beside the conversation and makes its title what the question is about. */
async function askAboutTitle() {
  renderChat();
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
    expect(composer().value).toBe('Byt layout på bilden till "Två innehållsdelar" (layout 1.3).')
  );
  const card = screen.getByRole("group", { name: "Citat" });
  expect(within(card).getByText("Bild 1 · Start")).toBeTruthy();
  // Nothing is sent until the reader sends it.
  expect(probe.sent).toEqual([]);

  // Another pick takes the place of the first, which was left as it was.
  await pick("Rubrik och innehåll");
  await waitFor(() =>
    expect(composer().value).toBe('Byt layout på bilden till "Rubrik och innehåll" (layout 1.2).')
  );

  fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
  await waitFor(() => expect(probe.sent).toHaveLength(1));
  expect(probe.sent[0]).toBe(
    `> Start\n> (Demo.pptx, file ${deckId}; slide one)\n\nByt layout på bilden till "Rubrik och innehåll" (layout 1.2).`
  );
});

// ---------------------------------------------------------------------
// Downloads outside the panel
// ---------------------------------------------------------------------

const downloadInAnswer = (name: string) =>
  fireEvent.click(
    within(screen.getByRole("log")).getByRole("button", { name: `Ladda ner ${name}` })
  );

/** A save the test answers. */
function heldSave() {
  let answer!: (id: string) => void;
  let refuse!: (error: Error) => void;
  const save = vi.fn<NonNullable<typeof probe.save>>(
    () =>
      new Promise((resolve, reject) => {
        answer = resolve;
        refuse = reject;
      })
  );
  probe.save = save;
  return {
    save,
    answer: (id: string) => act(async () => answer(id)),
    refuse: () => act(async () => refuse(new Error("Tjänsten svarar inte")))
  };
}

it("puts an edit made a moment ago in the download under the answer", async () => {
  const { save, answer } = heldSave();
  await askAboutTitle();
  await retitle("Ny rubrik");

  downloadInAnswer("Demo.pptx");
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(saveUrl).not.toHaveBeenCalled();
  await answer(savedId);
  await waitFor(() => expect(saveUrl).toHaveBeenCalledWith(`/signed/${savedId}`, "Demo.pptx"));
  expect(saveUrl).toHaveBeenCalledTimes(1);
});

it("waits for a save already on its way before the download under the answer", async () => {
  const { save, answer } = heldSave();
  await askAboutTitle();
  await retitle("Ny rubrik");
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1), { timeout: 3000 });

  downloadInAnswer("Demo.pptx");
  await answer(savedId);
  await waitFor(() => expect(saveUrl).toHaveBeenCalledWith(`/signed/${savedId}`, "Demo.pptx"));
  expect(save).toHaveBeenCalledTimes(1);
});

it("downloads nothing under the answer when the edit cannot be saved, and says so", async () => {
  const { refuse, save } = heldSave();
  await askAboutTitle();
  await retitle("Ny rubrik");
  downloadInAnswer("Demo.pptx");
  await waitFor(() => expect(save).toHaveBeenCalled());
  await refuse();

  await waitFor(() =>
    expect(probe.toast.error).toHaveBeenCalledWith(
      expect.stringMatching(/^Filen laddades inte ner/)
    )
  );
  expect(saveUrl).not.toHaveBeenCalled();
});

it("downloads another file at once while the presentation has unsaved edits", async () => {
  const { save } = heldSave();
  await askAboutTitle();
  await retitle("Ny rubrik");
  downloadInAnswer("Rapport.docx");
  await waitFor(() => expect(saveUrl).toHaveBeenCalledWith(`/signed/${report.id}`, "Rapport.docx"));
  expect(save).not.toHaveBeenCalled();
});

// ---------------------------------------------------------------------
// The version a question names when something else holds it back
// ---------------------------------------------------------------------

const attach = () =>
  act(async () => {
    fireEvent.change(document.querySelector('input[type="file"]')!, {
      target: { files: [new File(["x"], "underlag.pdf", { type: "application/pdf" })] }
    });
  });
const named = (title: string, id = savedId) =>
  `> ${title}\n> (Demo.pptx, file ${id}; slide one, slot 0)\n\nKorta ner`;
const composer = () => screen.getByRole("textbox", { name: /^Fråga / }) as HTMLTextAreaElement;
/** The edit has saved itself. */
const savedByItself = () =>
  waitFor(() => expect(screen.getByText("Sparat")).toBeTruthy(), { timeout: 3000 });

it("names the saved version when the edit saved itself before the upload was done", async () => {
  probe.save = async () => savedId;
  await askAboutTitle();
  await retitle("Ny rubrik");
  await attach();
  ask("Korta ner");
  await savedByItself();
  expect(probe.sent).toEqual([]);

  await act(async () => probe.uploaded!());
  await waitFor(() => expect(probe.sent).toEqual([named("Ny rubrik")]));
});

it("names the saved version when the upload is done before the edit is saved", async () => {
  const { save, answer } = heldSave();
  await askAboutTitle();
  await retitle("Ny rubrik");
  await attach();
  ask("Korta ner");
  await act(async () => probe.uploaded!());
  await waitFor(() => expect(save).toHaveBeenCalled());
  expect(probe.sent).toEqual([]);

  await answer(savedId);
  await waitFor(() => expect(probe.sent).toEqual([named("Ny rubrik")]));
});

it("names the version of an edit made while the question waits for a model switch", async () => {
  probe.save = async () => savedId;
  await askAboutTitle();
  let switched!: () => void;
  void queuePartnerUpdate(() => new Promise<void>((resolve) => (switched = resolve)));
  ask("Korta ner");
  await retitle("Ny rubrik");
  await act(async () => switched());
  await waitFor(() => expect(probe.sent).toEqual([named("Ny rubrik")]));
});

it("stays about the slide it was asked about when another is shown while it waits", async () => {
  probe.save = async () => savedId;
  await askAboutTitle();
  await retitle("Ny rubrik");
  await attach();
  ask("Korta ner");
  fireEvent.click(screen.getByRole("button", { name: "Nästa bild" }));
  await savedByItself();
  await act(async () => probe.uploaded!());
  await waitFor(() => expect(probe.sent).toEqual([named("Ny rubrik")]));
});

it.each([
  ["the panel is closed", () => fireEvent.click(screen.getByRole("button", { name: "Stäng" }))],
  [
    "another file is opened",
    () =>
      fireEvent.click(
        within(screen.getByRole("log")).getByRole("button", {
          name: "Förhandsgranska Rapport.docx"
        })
      )
  ]
])("names the saved version when %s while the question waits", async (_, leave) => {
  probe.save = async () => savedId;
  await askAboutTitle();
  await retitle("Ny rubrik");
  await attach();
  ask("Korta ner");
  leave();
  // Leaving the presentation saves the edit on the way out.
  await waitFor(() => expect(screen.queryByRole("button", { name: "Nästa bild" })).toBeNull());
  await act(async () => probe.uploaded!());
  await waitFor(() => expect(probe.sent).toEqual([named("Ny rubrik")]));
});

it("keeps the question, the file and the slide when the edit cannot be saved", async () => {
  const { save, refuse } = heldSave();
  await askAboutTitle();
  await retitle("Ny rubrik");
  await attach();
  ask("Korta ner");
  await act(async () => probe.uploaded!());
  await waitFor(() => expect(save).toHaveBeenCalled());
  await refuse();

  await waitFor(() =>
    expect(probe.toast.error).toHaveBeenCalledWith(expect.stringMatching(/^Frågan skickades inte/))
  );
  expect(probe.sent).toEqual([]);
  expect(composer().value).toBe("Korta ner");
  expect(screen.getByText("underlag.pdf")).toBeTruthy();
  expect(
    within(screen.getByRole("group", { name: "Citat" })).getByText("Bild 1 · Ny rubrik · Rubrik")
  ).toBeTruthy();
});

it("takes a stopped question back about the version saved meanwhile", async () => {
  probe.save = async () => savedId;
  await askAboutTitle();
  await retitle("Ny rubrik");
  await attach();
  ask("Korta ner");
  await savedByItself();
  fireEvent.click(screen.getByRole("button", { name: /^Stoppa/ }));
  await waitFor(() => expect(composer().value).toBe("Korta ner"));

  await act(async () => probe.uploaded!());
  fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
  await waitFor(() => expect(probe.sent).toEqual([named("Ny rubrik")]));
});

it("tries a failed question again about the version saved since", async () => {
  probe.save = async () => savedId;
  probe.failSend = true;
  await askAboutTitle();
  ask("Korta ner");
  const again = await screen.findByRole("button", { name: "Försök igen" });
  // The question is back in the composer as it was written, with its slide.
  expect(composer().value).toBe("Korta ner");
  expect(screen.getByRole("group", { name: "Citat" })).toBeTruthy();

  await retitle("Ny rubrik");
  await savedByItself();
  fireEvent.click(again);
  await waitFor(() => expect(probe.sent).toEqual([named("Ny rubrik")]));
  expect(composer().value).toBe("");
  expect(screen.queryByRole("group", { name: "Citat" })).toBeNull();
});

it("leaves the slide of a failed question out of a new one begun meanwhile", async () => {
  let fail!: () => void;
  probe.heldFailure = new Promise((resolve) => (fail = resolve));
  probe.failSend = true;
  await askAboutTitle();
  ask("Korta ner");
  await waitFor(() => expect(composer().value).toBe(""));
  fireEvent.change(composer(), { target: { value: "Vad är klockan?" } });
  await act(async () => fail());

  await screen.findByRole("button", { name: "Försök igen" });
  expect(composer().value).toBe("Vad är klockan?");
  expect(screen.queryByRole("group", { name: "Citat" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
  await waitFor(() => expect(probe.sent).toEqual(["Vad är klockan?"]));
});

it("does not join a failed question with a slide picked for the next one", async () => {
  let fail!: () => void;
  probe.heldFailure = new Promise((resolve) => (fail = resolve));
  probe.failSend = true;
  await askAboutTitle();
  ask("Korta ner");
  await waitFor(() => expect(composer().value).toBe(""));
  fireEvent.click(screen.getByRole("button", { name: "Nästa bild" }));
  fireEvent.click(await screen.findByRole("button", { name: "Be om ändring: Fält 1" }));
  await act(async () => fail());

  // Nothing is typed yet, but the slide is the next question's.
  const again = await screen.findByRole("button", { name: "Försök igen" });
  expect(composer().value).toBe("");
  expect(screen.getByRole("group", { name: "Citat" }).textContent).toContain("Nästa steg");

  // The same words about the other slide are another question too: trying the
  // failed one again leaves them where they are.
  fireEvent.change(composer(), { target: { value: "Korta ner" } });
  fireEvent.click(again);
  await waitFor(() => expect(probe.sent).toHaveLength(1));
  expect(probe.sent[0]).toContain("> Start");
  expect(composer().value).toBe("Korta ner");
  expect(screen.getByRole("group", { name: "Citat" }).textContent).toContain("Nästa steg");
});

// ---------------------------------------------------------------------
// The moment after a save
// ---------------------------------------------------------------------

/** What the panel said and offered at every change of the page. */
function watchField() {
  const seen = { editable: new Set<boolean>(), states: [] as string[] };
  const look = () => {
    seen.editable.add(
      document.querySelector('[role="textbox"][aria-label="Fält 1"][contenteditable="true"]') !==
        null
    );
    const state = ["Sparar…", "Sparat"].find((text) => screen.queryByText(text)) ?? "";
    if (seen.states.at(-1) !== state) seen.states.push(state);
  };
  const observer = new MutationObserver(look);
  observer.observe(document.body, {
    childList: true,
    subtree: true,
    characterData: true,
    attributes: true
  });
  onTestFinished(() => observer.disconnect());
  return seen;
}

// The conversation lists a saved version a moment after the panel shows it:
// its messages are drawn at intervals.
it("keeps the field open and the save going while the conversation catches up with a new version", async () => {
  const saves = [savedId, uploadId, report.id];
  const save = vi.fn<NonNullable<typeof probe.save>>(async () => saves.shift()!);
  probe.save = save;
  await askAboutTitle();
  await retitle("B");
  const watched = watchField();
  const typed = async (text: string) => {
    const textbox = screen.getByRole("textbox", { name: "Fält 1" });
    await act(async () => {
      textbox.querySelector("p")!.textContent = text;
    });
  };
  const download = () => downloadInAnswer("Demo.pptx");

  download();
  await waitFor(() => expect(saveUrl).toHaveBeenCalledTimes(1));
  // At once, before the messages are drawn again.
  await typed("C");
  download();
  await waitFor(() => expect(saveUrl).toHaveBeenCalledTimes(2));
  await typed("D");
  ask("Korta ner");
  await waitFor(() => expect(probe.sent).toHaveLength(1));

  expect(save.mock.calls.map(([from]) => from)).toEqual([deckId, savedId, uploadId]);
  expect(probe.sent[0]).toContain(`> D\n> (Demo.pptx, file ${report.id}; slide one, slot 0)`);
  expect(probe.toast.error).not.toHaveBeenCalled();
  await waitFor(() => expect(watched.states.at(-1)).toBe("Sparat"));
  expect([...watched.editable]).toEqual([true]);
  expect(watched.states).not.toContain("");
});

// The version a save replaces is gone from the conversation before the panel
// has moved on to the new one.
it("keeps the field open when a save takes the place of the version on show", async () => {
  probe.replaces = true;
  const saves = [savedId, uploadId];
  const save = vi.fn<NonNullable<typeof probe.save>>(async () => saves.shift()!);
  probe.save = save;
  await askAboutTitle();
  await retitle("B");
  const watched = watchField();
  downloadInAnswer("Demo.pptx");
  await waitFor(() => expect(saveUrl).toHaveBeenCalledWith(`/signed/${savedId}`, "Demo.pptx"));
  const textbox = screen.getByRole("textbox", { name: "Fält 1" });
  await act(async () => {
    textbox.querySelector("p")!.textContent = "C";
  });
  ask("Korta ner");
  await waitFor(() => expect(probe.sent).toHaveLength(1));

  expect(save.mock.calls.map(([from]) => from)).toEqual([deckId, savedId]);
  expect(probe.sent[0]).toContain(`> C\n> (Demo.pptx, file ${uploadId}; slide one, slot 0)`);
  expect([...watched.editable]).toEqual([true]);
  // One presentation to download, not one for each time the reader paused.
  expect(
    within(screen.getByRole("log")).getAllByRole("button", { name: "Ladda ner Demo.pptx" })
  ).toHaveLength(1);
});

// The backend has the file in the conversation only when the answer is
// complete: a version saved before that would be refused.
it("lets a presentation be edited once the answer that makes it is complete", async () => {
  const save = vi.fn<NonNullable<typeof probe.save>>(async () => savedId);
  probe.save = save;
  renderChat();
  ask("Gör en till");
  await waitFor(() => expect(probe.live).not.toBeNull());
  const call = { toolCallId: "call-1", toolName: "create_presentation", dynamic: true };
  const made = { ...deck, id: uploadId, name: "Ny.pptx", created_at: "2026-10-01T09:00:00Z" };
  await act(async () => {
    for (const chunk of [
      {
        type: "tool-input-available",
        ...call,
        input: {},
        providerMetadata: { eneo: { purpose: "file_creation" } }
      },
      {
        type: "file",
        url: "/files/ny",
        mediaType: made.mimetype,
        providerMetadata: { eneo: { ...made, tool_call_id: "call-1" } }
      },
      { type: "tool-output-available", toolCallId: "call-1", output: "", dynamic: true }
    ])
      probe.live!.enqueue(chunk);
  });

  // It opens by itself, to be read.
  expect(await screen.findByText("Kan redigeras när svaret är klart")).toBeTruthy();
  await screen.findByRole("button", { name: "Nästa bild" });
  expect(screen.queryByRole("button", { name: "Fält 1 Start" })).toBeNull();

  await act(async () => {
    probe.live!.enqueue({ type: "finish" });
    probe.live!.close();
  });
  await screen.findByRole("button", { name: "Fält 1 Start" });
  expect(screen.queryByText("Kan redigeras när svaret är klart")).toBeNull();
  await retitle("Ny rubrik");
  await savedByItself();
  expect(save.mock.calls.map(([from]) => from)).toEqual([uploadId]);
});
