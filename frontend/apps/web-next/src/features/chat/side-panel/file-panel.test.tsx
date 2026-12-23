// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { useSyncExternalStore } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { saveUrl } from "@/features/files/signed-file-url";
import { signedOriginalUrl } from "@/features/files/signed-original-url";
import { loadPreview } from "@/features/workspace/preview/load-preview";
import { EneoApiError } from "@/lib/api/errors";
import { renderInApp } from "@/test/render";
import { FilePanel } from "./file-panel";
import type { PanelContents } from "./panel-contents";
import { PanelContentsList } from "./panel-contents-list";
import { SidePanelStore } from "./side-panel-store";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/workspace/preview/load-preview", () => ({
  loadPreview: vi.fn(),
  PreviewTooLargeError: class extends Error {}
}));
vi.mock("@/features/files/signed-original-url", () => ({ signedOriginalUrl: vi.fn() }));
vi.mock("@/features/files/signed-file-url", () => ({
  saveUrl: vi.fn(),
  toastDownloadError: vi.fn()
}));

// The field's editor scrolls to its caret; jsdom gives a range no boxes.
Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();

afterEach(cleanup);
beforeEach(() => {
  vi.mocked(saveUrl).mockReset();
  vi.mocked(signedOriginalUrl).mockReset();
  vi.mocked(signedOriginalUrl).mockImplementation((_, id) => Promise.resolve(`/signed/${id}`));
});

const deck = {
  id: "deck",
  name: "Demo.pptx",
  mimetype: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  size: 100
};
const model = (title: string, second = "Nästa steg") =>
  JSON.stringify({
    schema: 1,
    template_version: "eneo-v1",
    slides: [
      { id: "one", layout: "1.1", fields: [{ slot: 0, text: title }] },
      { id: "two", layout: "1.1", fields: [{ slot: 0, text: second }] }
    ]
  });

type Save = (content: string, from?: string) => Promise<typeof deck>;

function Panel({
  store,
  save,
  versionsOf = () => []
}: {
  store: SidePanelStore;
  save: Save;
  versionsOf?: () => (typeof deck)[];
}) {
  useSyncExternalStore(store.subscribe, store.getVersion);
  return (
    <FilePanel
      panel={store}
      versionsOf={versionsOf}
      exportOf={() => null}
      saverOf={() => ({ save })}
      switcher={null}
      maximise={null}
      narrow={false}
    />
  );
}

async function openDeck(save: Save, text = model("Start")) {
  const store = new SidePanelStore(() => Promise.resolve("/file"));
  store.setBesideConversation(true);
  vi.mocked(loadPreview).mockResolvedValue({
    kind: "pptx",
    bytes: new ArrayBuffer(0),
    text,
    images: {}
  });
  store.arrive(deck);
  renderInApp(<Panel store={store} save={save} />);
  await screen.findByRole("button", { name: /Start/ });
  return store;
}

const download = () => screen.getByRole("button", { name: /Ladda ner/ });

it("puts an edit made a moment ago in the download", async () => {
  let answer!: (file: typeof deck) => void;
  const save = vi.fn<Save>(() => new Promise((resolve) => (answer = resolve)));
  const store = await openDeck(save);
  act(() => store.setEdits(deck.id, model("Ny rubrik")));
  expect(screen.getByText("Sparar…")).toBeTruthy();

  fireEvent.click(download());
  // The edit is saved first, without waiting for it to rest.
  await vi.waitFor(() => expect(save).toHaveBeenCalledWith(model("Ny rubrik"), deck.id));
  expect(signedOriginalUrl).not.toHaveBeenCalled();

  await act(async () => answer({ ...deck, id: "deck-2" }));
  await vi.waitFor(() => expect(saveUrl).toHaveBeenCalledWith("/signed/deck-2", deck.name));
  expect(screen.getByText("Sparat")).toBeTruthy();
});

it("keeps the text and offers to save again when saving fails", async () => {
  const save = vi
    .fn<Save>()
    .mockRejectedValueOnce(new TypeError("Failed to fetch"))
    .mockResolvedValueOnce({ ...deck, id: "deck-2" });
  const store = await openDeck(save);
  act(() => store.setEdits(deck.id, model("Ny rubrik")));

  fireEvent.click(download());
  expect(await screen.findByText("Det gick inte att spara just nu")).toBeTruthy();
  expect(screen.getByText("Inte sparat")).toBeTruthy();
  // Nothing older is handed over as the current file.
  expect(saveUrl).not.toHaveBeenCalled();
  expect(store.editsOf(deck)).toBe(model("Ny rubrik"));

  const again = screen.getByRole("button", { name: "Försök igen" });
  again.focus();
  fireEvent.click(again);
  await vi.waitFor(() => expect(store.file?.id).toBe("deck-2"));
  expect(save).toHaveBeenLastCalledWith(model("Ny rubrik"), deck.id);
  expect(screen.queryByText("Det gick inte att spara just nu")).toBeNull();
  // The button went with the notice: the focus is on the document, and the save is said.
  await vi.waitFor(() => expect(document.activeElement).not.toBe(document.body));
  expect(document.activeElement!.closest("[data-part], header")).toBeNull();
  await vi.waitFor(() =>
    expect(
      screen
        .getAllByRole("status")
        .some((region) => region.textContent === "Alla ändringar sparade")
    ).toBe(true)
  );
});

it("names the slide whose text does not fit and opens it", async () => {
  const refusal = new EneoApiError("Slide 2, slot 0: Text too long", {
    status: 400,
    details: {
      reason: "presentation_content_too_long",
      problems: [{ slide: 2, slot: 0, kind: "text_too_long" }]
    }
  });
  // The second slide's title is the one that is too long; the edit is on the first.
  const store = await openDeck(
    vi.fn<Save>().mockRejectedValue(refusal),
    model("Start", "En mycket lång rubrik")
  );
  act(() => store.setEdits(deck.id, model("Ny rubrik", "En mycket lång rubrik")));
  await act(() => store.flush());

  expect(await screen.findByText("Innehållet får inte plats på bild 2")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Visa bild 2" }));
  expect(await screen.findByText("Texten får inte plats i rutan. Korta ner den.")).toBeTruthy();
  const box = await screen.findByRole("textbox", { name: "Fält 1" });
  expect(box.textContent).toBe("En mycket lång rubrik");
  await vi.waitFor(() => expect(document.activeElement).toBe(box));
});

it("opens the speaker notes when they are what is too long", async () => {
  const refusal = new EneoApiError("Text too long: slide 2, slot notes", {
    status: 400,
    details: {
      reason: "presentation_content_too_long",
      problems: [{ slide: 2, slot: "notes", kind: "text_too_long" }]
    }
  });
  const text = JSON.parse(model("Start"));
  text.slides[1].notes = "Lång anteckning";
  const store = await openDeck(vi.fn<Save>().mockRejectedValue(refusal), JSON.stringify(text));
  text.slides[0].fields[0].text = "Ny rubrik";
  act(() => store.setEdits(deck.id, JSON.stringify(text)));
  await act(() => store.flush());

  // Moving detail to the notes is no way out here, so it is not suggested.
  expect(
    await screen.findByText(
      "Korta talaranteckningarna. Ändringarna sparas när de är tillräckligt korta."
    )
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Visa bild 2" }));
  const notes = await screen.findByRole("textbox", { name: "Talaranteckningar" });
  await vi.waitFor(() => expect(document.activeElement).toBe(notes));
  const message = screen.getByText("Talaranteckningarna är för långa. Korta ner dem.");
  expect(notes.getAttribute("aria-describedby")).toBe(message.id);
});

it("makes a field what the next question is about, and keeps it so through a save", async () => {
  const save = vi.fn<Save>().mockResolvedValue({ ...deck, id: "deck-2" });
  const store = await openDeck(save);

  fireEvent.click(screen.getByRole("button", { name: "Be om ändring: Fält 1" }));
  expect(store.quote).toMatchObject({
    fileId: deck.id,
    text: "Start",
    locator: "slide one, slot 0",
    place: { number: 1, title: "Start", kind: "title" }
  });
  expect(await screen.findByText("Med i din nästa fråga")).toBeTruthy();

  // Edited and saved: the question is about the same field, in the new version.
  act(() => store.setEdits(deck.id, model("Ny rubrik")));
  await act(() => store.flush());
  expect(store.quote).toMatchObject({ fileId: "deck-2", text: "Ny rubrik" });
  expect(screen.getByText("Med i din nästa fråga")).toBeTruthy();
});

// ---------------------------------------------------------------------
// What is typed while a save is on its way
// ---------------------------------------------------------------------

/** A saver whose answers the test gives, in the order the saves were asked for. */
function heldSaves() {
  const waiting: { resolve: (file: typeof deck) => void; reject: (error: unknown) => void }[] = [];
  const save = vi.fn<Save>(
    () => new Promise((resolve, reject) => waiting.push({ resolve, reject }))
  );
  return {
    save,
    contents: () => save.mock.calls.map(([content]) => content),
    confirm: (index: number) =>
      act(async () => waiting[index]!.resolve({ ...deck, id: `deck-${index + 2}` })),
    refuse: (index: number) =>
      act(async () => waiting[index]!.reject(new TypeError("Failed to fetch")))
  };
}

/** Types `title` in the first slide's title, opening its field if needed. */
async function retitle(title: string) {
  const closed = screen.queryByRole("button", { name: /^Fält 1 / });
  if (closed) fireEvent.click(closed);
  const box = await screen.findByRole("textbox", { name: "Fält 1" });
  await act(async () => {
    box.querySelector("p")!.textContent = title;
  });
}

it("saves the text a reader went back to while a save of the other text was on its way", async () => {
  const { save, contents, confirm } = heldSaves();
  const store = await openDeck(save);
  await retitle("B");
  act(() => void store.flush());
  await retitle("Start");
  await confirm(0);

  // B is what the server holds: going back is a change to save, and not saved until it is.
  await vi.waitFor(() => expect(contents()).toEqual([model("B"), model("Start")]));
  expect(save).toHaveBeenLastCalledWith(model("Start"), "deck-2");
  expect(screen.queryByText("Sparat")).toBeNull();

  await confirm(1);
  expect(store.file?.id).toBe("deck-3");
  expect(screen.getByText("Sparat")).toBeTruthy();
  expect(screen.getByRole("textbox", { name: "Fält 1" }).textContent).toBe("Start");
});

it("saves only the last of several texts typed during a slow save", async () => {
  const { save, contents, confirm } = heldSaves();
  const store = await openDeck(save);
  await retitle("B");
  act(() => void store.flush());
  for (const title of ["C", "Start", "D", "E"]) await retitle(title);
  expect(save).toHaveBeenCalledTimes(1);

  await confirm(0);
  await vi.waitFor(() => expect(contents()).toEqual([model("B"), model("E")]));
  await confirm(1);
  expect(screen.getByText("Sparat")).toBeTruthy();
  expect(save).toHaveBeenCalledTimes(2);
});

it("has nothing left to save when the save of a text already taken back fails", async () => {
  const { save, refuse } = heldSaves();
  const store = await openDeck(save);
  await retitle("B");
  let flushed!: Promise<boolean>;
  act(() => void (flushed = store.flush()));
  await retitle("Start");
  await refuse(0);

  await expect(flushed).resolves.toBe(true);
  expect(store.dirty).toBe(false);
  expect(screen.queryByText("Det gick inte att spara just nu")).toBeNull();
  expect(screen.queryByText("Inte sparat")).toBeNull();
  expect(save).toHaveBeenCalledTimes(1);
});

it("saves the newer text by itself when the save of the older one fails", async () => {
  const { save, contents, confirm, refuse } = heldSaves();
  const store = await openDeck(save);
  await retitle("B");
  act(() => void store.flush());
  await retitle("C");
  await refuse(0);

  await vi.waitFor(() => expect(contents()).toEqual([model("B"), model("C")]));
  expect(save).toHaveBeenLastCalledWith(model("C"), deck.id);
  await confirm(1);
  expect(screen.getByText("Sparat")).toBeTruthy();
});

it("makes no version of an edit taken back before it was saved", async () => {
  const { save } = heldSaves();
  const store = await openDeck(save);
  await retitle("B");
  expect(store.dirty).toBe(true);
  await retitle("Start");

  expect(store.dirty).toBe(false);
  await act(() => store.flush());
  expect(save).not.toHaveBeenCalled();
});

// ---------------------------------------------------------------------
// Versions
// ---------------------------------------------------------------------

/** Every kind of content in one slide, each naming the version it is from. */
const versionModel = (version: string, title = `Rubrik ${version}`) =>
  JSON.stringify({
    schema: 1,
    template_version: "eneo-v1",
    slides: [
      {
        id: "one",
        layout: "1.1",
        fields: [
          { slot: 0, text: title },
          { slot: 1, bullets: [`Punkt ${version}`] },
          { slot: 2, table: [["Kolumn"], [`Cell ${version}`]] }
        ],
        notes: `Anteckning ${version}`
      }
    ]
  });
const nextOf: Record<string, string> = { deck: "deck-2", "deck-2": "deck-3" };

/** A presentation the reader saves versions of; each is loaded with its own content. */
async function openVersions() {
  const contents: Record<string, string> = { deck: versionModel("ett") };
  const versions = [deck];
  const save = vi.fn<Save>(async (content, from = deck.id) => {
    const version = { ...deck, id: nextOf[from]!, revises_file_id: from };
    contents[version.id] = content;
    versions.push(version);
    return version;
  });
  vi.mocked(loadPreview).mockImplementation(async (file) => ({
    kind: "pptx",
    bytes: new TextEncoder().encode(contents[(file as typeof deck).id]).buffer as ArrayBuffer,
    text: contents[(file as typeof deck).id]!,
    images: {}
  }));
  const store = new SidePanelStore(() => Promise.resolve("/file"));
  store.setBesideConversation(true);
  store.arrive(deck);
  renderInApp(<Panel store={store} save={save} versionsOf={() => [...versions]} />);
  await screen.findByRole("button", { name: /Rubrik ett/ });
  const edit = async (content: string) => {
    act(() => store.setEdits(store.file!.id, content));
    await act(() => store.flush());
  };
  return { store, save, edit, versions };
}

/** What the panel shows is all of one version: title, bullets, table and notes. */
async function expectVersion(version: string) {
  // The panel is done loading once it shows a title of some version.
  await screen.findByText(/^Rubrik /);
  for (const part of ["Rubrik", "Punkt", "Cell", "Anteckning"]) {
    expect(screen.getByText(`${part} ${version}`)).toBeTruthy();
  }
  for (const other of ["ett", "två", "tre"].filter((name) => name !== version)) {
    expect(screen.queryByText(new RegExp(`(Rubrik|Punkt|Cell|Anteckning) ${other}`))).toBeNull();
  }
}

it("shows an earlier version with its own content after an edit was saved", async () => {
  const { store, edit } = await openVersions();
  await edit(versionModel("två"));
  await vi.waitFor(() => expect(store.previewBehind).toBe(false));

  act(() => store.open(deck));
  await vi.waitFor(() => expect(store.status).toBe("ready"));
  await expectVersion("ett");
  // An earlier version is read, not edited.
  expect(screen.queryByRole("button", { name: /Rubrik ett/ })).toBeNull();
});

it("shows an earlier version opened before the saved one has loaded", async () => {
  const { store, edit } = await openVersions();
  let load!: () => void;
  const loaded = vi.mocked(loadPreview).getMockImplementation()!;
  vi.mocked(loadPreview).mockImplementationOnce(async (...args) => {
    await new Promise<void>((resolve) => (load = resolve));
    return loaded(...args);
  });
  await edit(versionModel("två"));
  expect(store.previewBehind).toBe(true);

  act(() => store.open(deck));
  await vi.waitFor(() => expect(store.status).toBe("ready"));
  await act(async () => load());
  await expectVersion("ett");
});

it("shows each version's own content and slides when going between three", async () => {
  const { store, edit, versions } = await openVersions();
  await edit(versionModel("två"));
  await edit(versionModel("tre"));

  for (const [index, name] of [
    [0, "ett"],
    [1, "två"],
    [2, "tre"],
    [0, "ett"],
    [2, "tre"],
    [1, "två"]
  ] as const) {
    act(() => store.open(versions[index]!));
    await vi.waitFor(() => expect(store.status).toBe("ready"));
    await expectVersion(name);
    // The slides are drawn from the same version as the content.
    expect(store.content?.kind).toBe("pptx");
    const { bytes, text } = store.content as { bytes: ArrayBuffer; text: string };
    expect(new TextDecoder().decode(bytes)).toBe(text);
    expect(text).toBe(versionModel(name));
  }
});

it("keeps the field being typed in, and its focus, through a save", async () => {
  const { save, confirm } = heldSaves();
  const store = await openDeck(save);
  await retitle("B");
  const box = screen.getByRole("textbox", { name: "Fält 1" });
  box.focus();
  act(() => void store.flush());
  await confirm(0);

  expect(store.file?.id).toBe("deck-2");
  expect(screen.getByRole("textbox", { name: "Fält 1" })).toBe(box);
  expect(document.activeElement).toBe(box);
});

it("downloads the version chosen in the history, whatever was saved after it", async () => {
  const { store, edit } = await openVersions();
  await edit(versionModel("två"));
  act(() => store.open(deck));
  await vi.waitFor(() => expect(store.status).toBe("ready"));

  fireEvent.click(download());
  await vi.waitFor(() => expect(saveUrl).toHaveBeenCalledWith("/signed/deck", deck.name));
});

it("downloads the edited presentation from the list of the conversation's files", async () => {
  const { save, confirm } = heldSaves();
  const store = await openDeck(save);
  const contents = {
    views: [],
    documents: [{ id: deck.id, latest: deck, versions: [deck] }],
    uploads: [],
    uploadGroups: null
  } as unknown as PanelContents;
  renderInApp(
    <PanelContentsList panel={store} contents={contents} onFile={vi.fn()} onView={vi.fn()} />
  );
  await retitle("B");

  fireEvent.click(screen.getAllByRole("button", { name: /Ladda ner/ }).at(-1)!);
  await vi.waitFor(() => expect(save).toHaveBeenCalled());
  expect(saveUrl).not.toHaveBeenCalled();
  await confirm(0);
  await vi.waitFor(() => expect(saveUrl).toHaveBeenCalledWith("/signed/deck-2", deck.name));
});
