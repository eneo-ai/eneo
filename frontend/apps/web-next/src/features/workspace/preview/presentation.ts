import type { PreviewContent } from "./load-preview";
export type Deck = {
  schema: 1;
  template_version: string;
  layout_names?: Record<string, string>;
  slides: {
    id: string;
    layout: string;
    fields: {
      slot: number;
      text?: string;
      bullets?: string[];
      table?: string[][];
      image?: string;
      /** What the image shows, in the assistant's words; empty for decoration. */
      alt?: string;
    }[];
    notes?: string;
  }[];
};

/** A part of a slide whose content is too long: for its placeholder, or to be saved. */
export type SlideProblem = {
  /** The slide's number in the presentation, from 1. */
  slide: number;
  slot: number | "notes";
  kind: "text_too_long" | "table_too_large";
};

/** The content a save refused, with the slots of it that do not fit their slides. */
export type RejectedDeck = { content: string; problems: SlideProblem[] };

/** Read only the bounded Eneo model and its raster media. Never render Office XML as HTML. */
export async function presentationPreview(bytes: ArrayBuffer): Promise<PreviewContent> {
  const { unzipSync, strFromU8 } = await import("fflate");
  let remaining = 32 * 1024 * 1024;
  const manifest = "customXml/eneo.xml";
  const parts = unzipSync(new Uint8Array(bytes), {
    filter(entry) {
      if (entry.name !== manifest && !/^ppt\/media\/image\d+\.(png|jpe?g)$/i.test(entry.name))
        return false;
      remaining -= entry.originalSize;
      if (
        remaining < 0 ||
        entry.originalSize > 100 * entry.size ||
        (entry.name === manifest && entry.originalSize > 250000)
      )
        throw new Error("Presentation exceeds preview limits");
      return true;
    }
  });
  if (!parts[manifest]) throw new Error("Missing presentation model");
  const root = new DOMParser().parseFromString(
    strFromU8(parts[manifest]),
    "application/xml"
  ).documentElement;
  if (root.localName !== "presentation" || root.namespaceURI !== "urn:eneo:presentation:1")
    throw new Error("Unknown presentation model");
  const deck: Deck = JSON.parse(root.textContent ?? "");
  if (deck.schema !== 1 || !deck.slides?.length || deck.slides.length > 100)
    throw new Error("Invalid presentation");
  const images: Record<string, string> = {};
  const used = new Set(deck.slides.flatMap((s) => s.fields.map((f) => f.image)));
  for (const [name, data] of Object.entries(parts)) {
    if (name === manifest) continue;
    const digest = await crypto.subtle.digest("SHA-256", new Uint8Array(data));
    const key = Array.from(new Uint8Array(digest), (n) => n.toString(16).padStart(2, "0")).join("");
    if (!used.has(key)) continue;
    const format = /\.png$/i.test(name) ? "png" : "jpeg";
    images[key] = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(new Blob([new Uint8Array(data)], { type: "image/" + format }));
    });
  }
  return { kind: "pptx", bytes, text: JSON.stringify(deck), images };
}
