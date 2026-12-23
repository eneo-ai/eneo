import type { Deck } from "./presentation";

/**
 * A slide of a presentation, or one part of it, by the ids the presentation's
 * own model uses: they stay the same when slides are reordered or a new
 * version is saved. A slide's number is worked out where it is shown.
 */
export type SlideReference = {
  slide: string;
  /** The slot of one field, the speaker notes, or null for the slide as a whole. */
  slot: number | "notes" | null;
};

/** What a reference points at, for a label: the slide's number and title, and the kind of part. */
export type SlidePlace = {
  /** The slide's number in the presentation as it is now, from 1. */
  number: number;
  /** The slide's title; empty when it has none. */
  title: string;
  kind: "slide" | "title" | "text" | "bullets" | "table" | "image" | "notes";
};

/**
 * The locator of a slide reference, in the words the presentation tools use:
 * `slide <id>`, `slide <id>, slot <n>` or `slide <id>, notes`.
 */
export const SLIDE_LOCATOR = /^slide ([A-Za-z0-9_-]{1,64})(?:, (?:slot (\d{1,5})|(notes)))?$/;

export const slideLocator = ({ slide, slot }: SlideReference) =>
  slot === null
    ? `slide ${slide}`
    : `slide ${slide}, ${slot === "notes" ? "notes" : `slot ${slot}`}`;

export function parseSlideLocator(locator: string | null | undefined): SlideReference | null {
  const match = locator ? SLIDE_LOCATOR.exec(locator) : null;
  if (!match) return null;
  return { slide: match[1]!, slot: match[3] ? "notes" : match[2] ? Number(match[2]) : null };
}

export const sameSlideReference = (a: SlideReference | null, b: SlideReference | null) =>
  a !== null && b !== null && a.slide === b.slide && a.slot === b.slot;

function parseDeck(deck: Deck | string): Deck | null {
  if (typeof deck !== "string") return deck;
  try {
    return JSON.parse(deck) as Deck;
  } catch {
    return null;
  }
}

function find(deck: Deck | string, reference: SlideReference) {
  const model = parseDeck(deck);
  const index = model?.slides.findIndex((slide) => slide.id === reference.slide) ?? -1;
  if (!model || index === -1) return null;
  const slide = model.slides[index]!;
  const field =
    typeof reference.slot === "number"
      ? slide.fields.find((item) => item.slot === reference.slot)
      : undefined;
  if (typeof reference.slot === "number" && !field) return null;
  return { model, index, slide, field };
}

/** The title a slide is known by: its title field, else the name of its layout. */
export const slideTitle = (deck: Deck, slide: Deck["slides"][number]) =>
  slide.fields.find((field) => field.slot === 0)?.text || deck.layout_names?.[slide.layout] || "";

/** Where `reference` stands in `deck` as it is now; null when the slide or its field is gone. */
export function slidePlace(deck: Deck | string, reference: SlideReference): SlidePlace | null {
  const found = find(deck, reference);
  if (!found) return null;
  const { model, index, slide, field } = found;
  const kind: SlidePlace["kind"] =
    reference.slot === null
      ? "slide"
      : reference.slot === "notes"
        ? "notes"
        : field!.bullets
          ? "bullets"
          : field!.table
            ? "table"
            : field!.image
              ? "image"
              : field!.slot === 0
                ? "title"
                : "text";
  return { number: index + 1, title: slideTitle(model, slide), kind };
}

// A table is quoted as Markdown with its header row, a few rows of it: the
// quote shows what was pointed at, the presentation itself holds the rest.
const TABLE_QUOTE_LENGTH = 1000;

function tableQuote(rows: string[][]): string {
  const cell = (text: string) => text.replace(/\s*\n\s*/g, " ").replace(/\|/g, "\\|") || " ";
  const line = (row: string[]) => `| ${row.map(cell).join(" | ")} |`;
  const header = rows[0] ?? [];
  const lines = [line(header), `|${header.map(() => " --- |").join("")}`];
  let length = lines[0]!.length + lines[1]!.length;
  for (const row of rows.slice(1)) {
    const next = line(row);
    if (length + next.length > TABLE_QUOTE_LENGTH) break;
    lines.push(next);
    length += next.length;
  }
  return lines.join("\n");
}

/**
 * The text of what `reference` points at, as the presentation holds it now;
 * empty for a part without text (a picture, an empty field), and null when
 * the slide or its field is gone.
 */
export function slideQuoteText(deck: Deck | string, reference: SlideReference): string | null {
  const found = find(deck, reference);
  if (!found) return null;
  const { model, slide, field } = found;
  if (reference.slot === null) return slideTitle(model, slide);
  if (reference.slot === "notes") return slide.notes ?? "";
  if (field!.bullets) return field!.bullets.join("\n");
  if (field!.table) return tableQuote(field!.table);
  return field!.text ?? "";
}
