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

function Panel({ store, save }: { store: SidePanelStore; save: Save }) {
  useSyncExternalStore(store.subscribe, store.getVersion);
  return (
    <FilePanel
      panel={store}
      versionsOf={() => []}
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

  fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
  await vi.waitFor(() => expect(store.file?.id).toBe("deck-2"));
  expect(save).toHaveBeenLastCalledWith(model("Ny rubrik"), deck.id);
  expect(screen.queryByText("Det gick inte att spara just nu")).toBeNull();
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
