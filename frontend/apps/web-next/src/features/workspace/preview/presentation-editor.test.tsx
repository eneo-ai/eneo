// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { strToU8, zipSync } from "fflate";
import { createRef } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import type { FilePreviewContentHandle } from "./file-preview-content";
import { PresentationEditor } from "./presentation-editor";
import { presentationPreview } from "./presentation";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const source = JSON.stringify({
  schema: 1,
  template_version: "original",
  layout_names: { "1.1": "Rubrik och innehåll" },
  slides: [
    {
      id: "start",
      layout: "1.1",
      fields: [
        { slot: 0, text: "Skolvägar" },
        { slot: 1, bullets: ["Första", "Andra"] },
        {
          slot: 2,
          table: [
            ["Vecka", "Aktivitet"],
            ["1", "Dialog"]
          ]
        }
      ],
      notes: "För mötet"
    }
  ]
});

it("reads the Eneo model and rejects a template without one", async () => {
  const xml = '<presentation xmlns="urn:eneo:presentation:1">' + source + "</presentation>";
  const bytes = zipSync({ "customXml/eneo.xml": strToU8(xml) });
  expect(await presentationPreview(new Uint8Array(bytes).buffer)).toEqual({
    kind: "pptx",
    text: source,
    bytes: new Uint8Array(bytes).buffer,
    images: {}
  });
  await expect(presentationPreview(new Uint8Array(zipSync({})).buffer)).rejects.toThrow(
    "Missing presentation model"
  );
});

it("previews the selected slide, revokes old URLs and keeps the editor separate", async () => {
  const post = vi.fn();
  const terminate = vi.fn();
  const revoke = vi.fn();
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = () => "blob:slide";
      static revokeObjectURL = revoke;
    }
  );
  vi.stubGlobal(
    "Worker",
    class {
      onmessage?: (message: { data: { index: number; image: Blob } }) => void;
      terminate = terminate;
      postMessage(data: { index: number; bytes?: ArrayBuffer }) {
        post(data);
        queueMicrotask(() =>
          this.onmessage?.({ data: { index: data.index, image: new Blob(["<svg/>"]) } })
        );
      }
    }
  );
  const bytes = new ArrayBuffer(4);
  const model = JSON.parse(source);
  model.slides.push({ ...model.slides[0], id: "next" });
  const changed = vi.fn();
  const { container, unmount } = renderInApp(
    <PresentationEditor
      source={JSON.stringify(model)}
      initialSlide="next"
      onSlideChange={changed}
      bytes={bytes}
      images={{}}
      editable
    />
  );
  expect((await screen.findByRole("img", { name: /Bild 2 av 2/ })).getAttribute("src")).toBe(
    "blob:slide"
  );
  expect(post).toHaveBeenCalledWith({ index: 1, bytes });
  await expectNoAxeViolations(container);
  fireEvent.click(screen.getByRole("button", { name: "Föregående bild" }));
  await screen.findByRole("img", { name: /Bild 1 av 2/ });
  expect(changed).toHaveBeenCalledWith("start");
  expect(post).toHaveBeenLastCalledWith({ index: 0 });
  expect(revoke).toHaveBeenCalledWith("blob:slide");
  fireEvent.click(screen.getByRole("button", { name: "Visa som lista" }));
  expect(screen.getByRole("button", { name: /Skolvägar/ })).toBeTruthy();
  expect(screen.queryByRole("img")).toBeNull();
  unmount();
  expect(terminate).toHaveBeenCalled();
});

it("edits one field at a time, saves by keyboard and discards edits", async () => {
  const ref = createRef<FilePreviewContentHandle>();
  const onSave = vi.fn();
  const { container } = renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(0)}
      source={source}
      ref={ref}
      images={{}}
      editable
      onSave={onSave}
    />
  );
  await expectNoAxeViolations(container);
  fireEvent.click(await screen.findByRole("button", { name: /Skolvägar/ }));
  const textbox = await screen.findByRole("textbox", { name: "Fält 1" });
  await act(async () => {
    textbox.querySelector("p")!.textContent = "Trygga vägar";
  });
  await vi.waitFor(() =>
    expect(JSON.parse(ref.current!.getContent()!).slides[0].fields[0].text).toBe("Trygga vägar")
  );
  fireEvent.keyDown(textbox, { key: "s", ctrlKey: true });
  expect(onSave).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: /Rad 2, kolumn 2/ }));
  expect(screen.getAllByRole("textbox")).toHaveLength(1);
  act(() => ref.current!.resetEditor());
  expect(ref.current!.getContent()).toBe(source);
  expect(screen.queryByRole("textbox")).toBeNull();
});

it("says what a picture shows in the assistant's words, else which field it is", () => {
  const model = JSON.parse(source);
  model.slides[0].fields = [
    { slot: 1, image: "chart", alt: "Kostnaden steg med 4 procent" },
    { slot: 2, image: "photo" },
    // Decoration, which a screen reader is to pass over.
    { slot: 3, image: "photo", alt: "" }
  ];
  const { container } = renderInApp(
    <PresentationEditor
      source={JSON.stringify(model)}
      bytes={new ArrayBuffer(0)}
      images={{ chart: "data:image/png;base64,", photo: "data:image/png;base64," }}
      editable
    />
  );
  fireEvent.click(screen.getByRole("button", { name: "Visa som lista" }));
  expect([...container.querySelectorAll("img")].map((image) => image.getAttribute("alt"))).toEqual([
    "Kostnaden steg med 4 procent",
    "Bild i fält 2",
    ""
  ]);
});

it("keeps previous versions read-only", async () => {
  renderInApp(
    <PresentationEditor bytes={new ArrayBuffer(0)} source={source} images={{}} editable={false} />
  );
  expect(await screen.findByText("För mötet")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Skolvägar/ })).toBeNull();
  expect(screen.queryByRole("textbox")).toBeNull();
});

it("keeps what the reader typed when the saved version arrives under it", async () => {
  const ref = createRef<FilePreviewContentHandle>();
  const typed = JSON.stringify({ ...JSON.parse(source), template_version: "typed" });
  // The server writes the same content its own way.
  const rewritten = JSON.stringify(JSON.parse(source), null, 1);
  const editor = (props: { source: string; edits?: string | null; saved?: string | null }) => (
    <PresentationEditor bytes={new ArrayBuffer(0)} ref={ref} images={{}} editable {...props} />
  );
  const { rerender } = renderInApp(editor({ source, edits: typed }));
  await screen.findByRole("button", { name: /Skolvägar/ });

  // Typed during the save: the content stays the reader's under the new version.
  rerender(editor({ source: rewritten, edits: typed, saved: source }));
  expect(ref.current!.getContent()).toBe(typed);
  // The editor stays open on its fields: nothing was mounted afresh.
  expect(screen.getByRole("button", { name: /Skolvägar/ })).toBeTruthy();

  // Nothing unsaved: the content is the saved one, and stays so as the file follows.
  rerender(editor({ source: rewritten + " ", edits: null, saved: typed }));
  expect(ref.current!.getContent()).toBe(typed);
});

it("says that the slide drawn is the last saved one while edits are being saved", async () => {
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = () => "blob:slide";
      static revokeObjectURL = () => {};
    }
  );
  vi.stubGlobal(
    "Worker",
    class {
      onmessage?: (message: { data: { index: number; image: Blob } }) => void;
      terminate() {}
      postMessage(data: { index: number }) {
        queueMicrotask(() =>
          this.onmessage?.({ data: { index: data.index, image: new Blob(["<svg/>"]) } })
        );
      }
    }
  );
  const bytes = new ArrayBuffer(4);
  const editor = (behind: boolean) => (
    <PresentationEditor bytes={bytes} source={source} images={{}} editable behind={behind} />
  );
  const { rerender } = renderInApp(editor(true));
  expect(await screen.findByText(/senast sparade bilden/)).toBeTruthy();
  rerender(editor(false));
  expect(screen.queryByText(/senast sparade bilden/)).toBeNull();
});

it("marks the slot a save refused until the reader changes it, and opens its slide", async () => {
  const ref = createRef<FilePreviewContentHandle>();
  const model = JSON.parse(source);
  model.slides.unshift({ id: "first", layout: "1.1", fields: [{ slot: 0, text: "Start" }] });
  const deck = JSON.stringify(model);
  const changed = vi.fn();
  const { container } = renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(0)}
      source={deck}
      edits={deck}
      ref={ref}
      images={{}}
      editable
      onChange={changed}
      rejected={{ content: deck, problems: [{ slide: 2, slot: 0, kind: "text_too_long" }] }}
    />
  );
  await screen.findByRole("button", { name: /Start/ });
  expect(screen.queryByText(/får inte plats/)).toBeNull();

  act(() => ref.current!.showSlide!(2));
  const message = await screen.findByText("Texten får inte plats i rutan. Korta ner den.");
  const field = screen.getByRole("button", { name: /Skolvägar/ });
  expect(field.getAttribute("aria-describedby")).toBe(message.id);
  await expectNoAxeViolations(container);

  fireEvent.click(field);
  const textbox = await screen.findByRole("textbox", { name: "Fält 1" });
  expect(textbox.getAttribute("aria-describedby")).toBe(message.id);
  await act(async () => {
    textbox.querySelector("p")!.textContent = "Kort";
  });
  await vi.waitFor(() => expect(changed).toHaveBeenCalled());
  expect(screen.queryByText(/får inte plats/)).toBeNull();
});

it("puts the focus in the field a save refused, a table's in its first cell", async () => {
  const ref = createRef<FilePreviewContentHandle>();
  const model = JSON.parse(source);
  model.slides.unshift({ id: "first", layout: "1.1", fields: [{ slot: 0, text: "Start" }] });
  const deck = JSON.stringify(model);
  const table = model.slides[1].fields.find((field: { table?: unknown }) => field.table).slot;
  renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(0)}
      source={deck}
      ref={ref}
      images={{}}
      editable
      rejected={{ content: deck, problems: [{ slide: 2, slot: table, kind: "table_too_large" }] }}
    />
  );
  await screen.findByRole("button", { name: /Start/ });

  act(() => ref.current!.showSlide!(2, 0));
  const title = await screen.findByRole("textbox", { name: "Fält 1" });
  await vi.waitFor(() => expect(document.activeElement).toBe(title));

  act(() => ref.current!.showSlide!(2, table));
  const cell = screen.getByRole("button", { name: /Rad 1, kolumn 1/ });
  expect(document.activeElement).toBe(cell);
  expect(document.getElementById(cell.getAttribute("aria-describedby")!)?.textContent).toMatch(
    /Tabellen/
  );
});

const twoSlides = () => {
  const model = JSON.parse(source);
  model.slides.push({ id: "next", layout: "1.1", fields: [{ slot: 0, text: "Nästa steg" }] });
  return JSON.stringify(model);
};

it("puts the focus back in speaker notes that are still open", () => {
  const editor = createRef<FilePreviewContentHandle>();
  renderInApp(
    <PresentationEditor
      ref={editor}
      source={source}
      bytes={new ArrayBuffer(0)}
      images={{}}
      editable
    />
  );
  fireEvent.click(screen.getByRole("button", { name: /^Talaranteckningar/ }));
  const notes = screen.getByRole("textbox", { name: "Talaranteckningar" });
  // The reader leaves the field, as for the button in the notice of the refused save.
  screen.getByRole("button", { name: "Visa som lista" }).focus();
  expect(document.activeElement).not.toBe(notes);
  act(() => editor.current!.showSlide!(1, "notes"));
  expect(document.activeElement).toBe(notes);
});

it("asks about a part of a slide and keeps saying which slide the question is about", async () => {
  const deck = twoSlides();
  const bytes = new ArrayBuffer(0);
  const onAsk = vi.fn();
  const editor = (context: { slide: string; slot: number | null } | null) => (
    <PresentationEditor
      bytes={bytes}
      source={deck}
      images={{}}
      editable
      onAsk={onAsk}
      context={context}
    />
  );
  const { container, rerender } = renderInApp(editor(null));
  fireEvent.click(await screen.findByRole("button", { name: "Be om ändring: Fält 2" }));
  expect(onAsk).toHaveBeenLastCalledWith({ slide: "start", slot: 1 });

  rerender(editor({ slide: "start", slot: 1 }));
  expect(screen.getByText("Med i din nästa fråga")).toBeTruthy();
  expect(screen.getByText("Din nästa fråga gäller ett fält på den här bilden.")).toBeTruthy();
  await expectNoAxeViolations(container);

  // Another slide is shown: the question is still about the first one.
  fireEvent.click(screen.getByRole("button", { name: "Nästa bild" }));
  await screen.findByRole("button", { name: /Nästa steg/ });
  expect(screen.getByText("Din nästa fråga gäller bild 1, inte bilden som visas.")).toBeTruthy();
  expect(screen.queryByText("Med i din nästa fråga")).toBeNull();
  expect(onAsk).toHaveBeenCalledOnce();

  // The slide as a whole is asked about from its own button.
  fireEvent.click(screen.getByRole("button", { name: "Be om ändring" }));
  expect(onAsk).toHaveBeenLastCalledWith({ slide: "next", slot: null });
});

it("offers no question about a version that cannot be edited", async () => {
  renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(0)}
      source={source}
      images={{}}
      editable={false}
      onAsk={vi.fn()}
    />
  );
  await screen.findByText("För mötet");
  expect(screen.queryByRole("button", { name: /Be om ändring/ })).toBeNull();
});

it("goes to a slide asked to be shown once, and then leaves the reader where they go", async () => {
  const deck = twoSlides();
  const bytes = new ArrayBuffer(0);
  const changed = vi.fn();
  const editor = (highlight: { text: string; locator: string } | null) => (
    <PresentationEditor
      bytes={bytes}
      source={deck}
      images={{}}
      editable
      onSlideChange={changed}
      highlight={highlight}
    />
  );
  const shown = { text: "Nästa steg", locator: "slide next, slot 0" };
  const { rerender } = renderInApp(editor(shown));
  await screen.findByRole("button", { name: /Nästa steg/ });
  await vi.waitFor(() => expect(changed).toHaveBeenLastCalledWith("next"));

  fireEvent.click(screen.getByRole("button", { name: "Föregående bild" }));
  await screen.findByRole("button", { name: /Skolvägar/ });
  // Drawn again with the same request: the reader stays where they went.
  rerender(editor(shown));
  expect(screen.getByRole("button", { name: /Skolvägar/ })).toBeTruthy();

  // Asked for again, it is shown again.
  rerender(editor({ ...shown }));
  expect(await screen.findByRole("button", { name: /Nästa steg/ })).toBeTruthy();
});

it("lists the template's layouts on a slide and asks for the one picked", async () => {
  const model = JSON.parse(source);
  model.layout_names = {
    "1.1": "Rubrik och innehåll",
    "1.2": "Två innehållsdelar",
    "1.3": "Endast rubrik"
  };
  const onAskLayout = vi.fn();
  const { container } = renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(0)}
      source={JSON.stringify(model)}
      images={{}}
      editable
      onAskLayout={onAskLayout}
    />
  );
  fireEvent.click(await screen.findByRole("button", { name: "Bildlayout: Rubrik och innehåll" }));
  const menu = await screen.findByRole("menu");
  expect(
    within(menu)
      .getAllByRole("menuitem")
      .map((item) => item.textContent)
  ).toEqual(["Rubrik och innehållAnvänds nu", "Två innehållsdelar", "Endast rubrik"]);
  // The layout in use cannot be asked for again.
  expect(
    within(menu)
      .getByRole("menuitem", { name: /Rubrik och innehåll/ })
      .getAttribute("aria-disabled")
  ).toBe("true");
  expect(screen.getByText(/Assistenten flyttar innehållet/)).toBeTruthy();
  await expectNoAxeViolations(container);

  fireEvent.click(within(menu).getByRole("menuitem", { name: "Två innehållsdelar" }));
  expect(onAskLayout).toHaveBeenCalledExactlyOnceWith("start", {
    id: "1.2",
    name: "Två innehållsdelar"
  });
});

it("only names the layout where there is nothing to pick or the version cannot be edited", async () => {
  const model = JSON.parse(source);
  model.layout_names = { "1.1": "Rubrik och innehåll", "1.2": "Två innehållsdelar" };
  // One layout to pick from: the name alone, among the fields.
  const { unmount } = renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(0)}
      source={source}
      images={{}}
      editable
      onAskLayout={vi.fn()}
    />
  );
  expect(await screen.findByText("Bildlayout · Rubrik och innehåll")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Bildlayout/ })).toBeNull();
  unmount();

  renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(0)}
      source={JSON.stringify(model)}
      images={{}}
      editable={false}
      onAskLayout={vi.fn()}
    />
  );
  expect(await screen.findByText("Bildlayout · Rubrik och innehåll")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Bildlayout/ })).toBeNull();
});

// ---------------------------------------------------------------------
// Editing on the drawn slide
// ---------------------------------------------------------------------

// The field's editor scrolls to its caret; jsdom gives a range no boxes.
Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();

const drawnAreas = [
  { slot: 0, x: 0.06, y: 0.07, width: 0.88, height: 0.13 },
  { slot: 1, x: 0.06, y: 0.25, width: 0.42, height: 0.6 }
];

/** A worker that draws every slide, with the places of its parts; `hold` keeps answers back. */
function stubDrawing(options: { areas?: typeof drawnAreas; ratio?: number; hold?: boolean } = {}) {
  let made = 0;
  const waiting: (() => void)[] = [];
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = () => `blob:slide-${++made}`;
      static revokeObjectURL = () => {};
    }
  );
  vi.stubGlobal(
    "Worker",
    class {
      onmessage?: (message: { data: unknown }) => void;
      terminate() {}
      postMessage(data: { index: number }) {
        const answer = () =>
          this.onmessage?.({
            data: {
              index: data.index,
              image: new Blob(["<svg/>"]),
              ratio: options.ratio ?? 16 / 9,
              areas: options.areas ?? drawnAreas
            }
          });
        if (options.hold && made > 0) waiting.push(answer);
        else queueMicrotask(answer);
      }
    }
  );
  return { release: () => act(() => waiting.splice(0).forEach((answer) => answer())) };
}

it("picks a part where it stands on the drawn slide and edits it under the slide", async () => {
  stubDrawing({ ratio: 4 / 3 });
  const ref = createRef<FilePreviewContentHandle>();
  const onChange = vi.fn();
  const { container } = renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(4)}
      source={source}
      ref={ref}
      images={{}}
      editable
      onChange={onChange}
    />
  );
  const title = await screen.findByRole("button", { name: "Redigera Rubrik: Skolvägar" });
  // The part is where the file puts it, in a slide of the file's own shape.
  expect(title.style.left).toBe("6%");
  expect(title.style.top).toBe("7%");
  expect(title.style.width).toBe("88%");
  expect(title.style.height).toBe("13%");
  expect(title.parentElement!.style.aspectRatio).toBe(String(4 / 3));
  expect(screen.getByRole("button", { name: "Redigera Punktlista: Första, Andra" })).toBeTruthy();
  // The table has no place in the drawing: it is reached from the list.
  expect(screen.queryByRole("button", { name: /^Redigera Tabell/ })).toBeNull();
  expect(screen.getByText(/Alla fält finns i listan/)).toBeTruthy();
  await expectNoAxeViolations(container);

  fireEvent.click(title);
  // The slide stays on show, and the text opens for typing under it.
  expect(screen.getByRole("img", { name: /Bild 1 av 1/ })).toBeTruthy();
  const part = screen.getByRole("group", { name: "Rubrik" });
  const textbox = await within(part).findByRole("textbox", { name: "Fält 1" });
  expect(title.getAttribute("aria-expanded")).toBe("true");
  await act(async () => {
    textbox.querySelector("p")!.textContent = "Trygga vägar";
  });
  await vi.waitFor(() =>
    expect(JSON.parse(ref.current!.getContent()!).slides[0].fields[0].text).toBe("Trygga vägar")
  );
  expect(onChange).toHaveBeenCalled();
  await expectNoAxeViolations(container);

  // Escape closes the part and gives the focus back to its place on the slide.
  fireEvent.keyDown(textbox, { key: "Escape" });
  await vi.waitFor(() => expect(screen.queryByRole("group", { name: "Rubrik" })).toBeNull());
  const again = screen.getByRole("button", { name: "Redigera Rubrik: Trygga vägar" });
  expect(document.activeElement).toBe(again);
});

it("opens a part without text to type in with the focus on the part", async () => {
  stubDrawing({ areas: [{ slot: 2, x: 0.5, y: 0.25, width: 0.44, height: 0.6 }] });
  const onAsk = vi.fn();
  renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(4)}
      source={source}
      images={{}}
      editable
      onAsk={onAsk}
    />
  );
  fireEvent.click(await screen.findByRole("button", { name: "Redigera Tabell: Vecka, Aktivitet" }));
  const part = screen.getByRole("group", { name: "Tabell" });
  await vi.waitFor(() => expect(document.activeElement).toBe(part));
  // Its cells are picked one at a time, and the part can be asked about from here.
  expect(within(part).getByRole("button", { name: /Rad 2, kolumn 2/ })).toBeTruthy();
  fireEvent.click(within(part).getByRole("button", { name: "Be om ändring: Fält 3" }));
  expect(onAsk).toHaveBeenCalledExactlyOnceWith({ slide: "start", slot: 2 });

  fireEvent.click(within(part).getByRole("button", { name: "Stäng fältet" }));
  expect(screen.queryByRole("group", { name: "Tabell" })).toBeNull();
});

it("has nothing to pick on the slide of a version that cannot be edited, or of a file without places", async () => {
  stubDrawing();
  const { unmount } = renderInApp(
    <PresentationEditor bytes={new ArrayBuffer(4)} source={source} images={{}} editable={false} />
  );
  await screen.findByRole("img", { name: /Bild 1 av 1/ });
  expect(screen.queryByRole("button", { name: /^Redigera / })).toBeNull();
  expect(screen.getByText("För mötet")).toBeTruthy();
  unmount();

  stubDrawing({ areas: [] });
  renderInApp(
    <PresentationEditor bytes={new ArrayBuffer(4)} source={source} images={{}} editable />
  );
  await screen.findByRole("img", { name: /Bild 1 av 1/ });
  expect(screen.queryByRole("button", { name: /^Redigera / })).toBeNull();
  // The list still has every field.
  expect(screen.getByText(/Visa som lista för att redigera dem/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Visa som lista" }));
  expect(screen.getByRole("button", { name: "Fält 1 Skolvägar" })).toBeTruthy();
});

it("keeps the slide and the open part on show while a saved version is drawn", async () => {
  const drawing = stubDrawing({ hold: true });
  const editor = (bytes: ArrayBuffer) => (
    <PresentationEditor bytes={bytes} source={source} images={{}} editable />
  );
  const { rerender } = renderInApp(editor(new ArrayBuffer(4)));
  fireEvent.click(await screen.findByRole("button", { name: "Redigera Rubrik: Skolvägar" }));
  const first = screen.getByRole("img", { name: /Bild 1 av 1/ }).getAttribute("src");

  // The saved version arrives: its drawing is not ready yet.
  rerender(editor(new ArrayBuffer(8)));
  expect(screen.getByRole("img", { name: /Bild 1 av 1/ }).getAttribute("src")).toBe(first);
  expect(screen.getByRole("group", { name: "Rubrik" })).toBeTruthy();
  expect(screen.getByText(/senast sparade bilden/)).toBeTruthy();

  await drawing.release();
  await vi.waitFor(() =>
    expect(screen.getByRole("img", { name: /Bild 1 av 1/ }).getAttribute("src")).not.toBe(first)
  );
  expect(screen.queryByText(/senast sparade bilden/)).toBeNull();
  expect(screen.getByRole("group", { name: "Rubrik" })).toBeTruthy();
});

it("opens a part asked to be shown under the drawn slide, marked as the question's", async () => {
  stubDrawing();
  renderInApp(
    <PresentationEditor
      bytes={new ArrayBuffer(4)}
      source={source}
      images={{}}
      editable
      onAsk={vi.fn()}
      context={{ slide: "start", slot: 1 }}
      highlight={{ text: "Första\nAndra", locator: "slide start, slot 1" }}
    />
  );
  const part = await screen.findByRole("group", { name: "Punktlista" });
  expect(within(part).getByText("Med i din nästa fråga")).toBeTruthy();
  expect(screen.getByRole("img", { name: /Bild 1 av 1/ })).toBeTruthy();
});

it("keeps a title within reach when a larger part covers the whole slide", async () => {
  stubDrawing({
    areas: [
      { slot: 0, x: 0.06, y: 0.07, width: 0.88, height: 0.13 },
      { slot: 1, x: 0, y: 0, width: 1, height: 1 }
    ]
  });
  renderInApp(
    <PresentationEditor bytes={new ArrayBuffer(4)} source={source} images={{}} editable />
  );
  const title = await screen.findByRole("button", { name: /^Redigera Rubrik/ });
  const cover = screen.getByRole("button", { name: /^Redigera Punktlista/ });
  expect(Number(title.style.zIndex)).toBeGreaterThan(Number(cover.style.zIndex));
});
