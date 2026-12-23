import { expect, it } from "vitest";
import { isLocator } from "./selection";
import type { Deck } from "./presentation";
import {
  parseSlideLocator,
  slideLocator,
  slidePlace,
  slideQuoteText,
  type SlideReference
} from "./slide-reference";

const deck = (order: string[]): Deck => {
  const slides: Deck["slides"] = [
    { id: "intro", layout: "1.0", fields: [{ slot: 0, text: "Inledning" }] },
    {
      id: "estimates",
      layout: "1.1",
      fields: [
        { slot: 0, text: "Uppskattningsrunda" },
        { slot: 1, bullets: ["Första", "Andra"] },
        {
          slot: 2,
          table: [
            ["Vecka", "Aktivitet"],
            ["1", "Dialog | möte"]
          ]
        },
        { slot: 3, image: "abc" },
        { slot: 4, text: "" }
      ],
      notes: "Säg detta"
    },
    { id: "untitled", layout: "2.0", fields: [{ slot: 1, text: "Brödtext" }] }
  ];
  return {
    schema: 1,
    template_version: "v1",
    layout_names: { "2.0": "Endast innehåll" },
    slides: order.map((id) => slides.find((slide) => slide.id === id)!)
  };
};
const original = deck(["intro", "estimates", "untitled"]);

it("writes a slide, a field of it and its notes as locators, and reads them back", () => {
  const references: [SlideReference, string][] = [
    [{ slide: "estimates", slot: null }, "slide estimates"],
    [{ slide: "estimates", slot: 1 }, "slide estimates, slot 1"],
    [{ slide: "slide_2-b", slot: "notes" }, "slide slide_2-b, notes"]
  ];
  for (const [reference, locator] of references) {
    expect(slideLocator(reference)).toBe(locator);
    expect(parseSlideLocator(locator)).toEqual(reference);
    // The quote parser tells it from the tail of a file name.
    expect(isLocator(locator)).toBe(true);
  }
  expect(parseSlideLocator("slide 4")).toEqual({ slide: "4", slot: null });
  expect(parseSlideLocator("slide a b")).toBeNull();
  expect(parseSlideLocator("occurrence 1 of 2")).toBeNull();
  expect(parseSlideLocator(null)).toBeNull();
});

it("says where a part stands by the slide's place now, not the place it had", () => {
  const bullets = { slide: "estimates", slot: 1 };
  expect(slidePlace(original, bullets)).toEqual({
    number: 2,
    title: "Uppskattningsrunda",
    kind: "bullets"
  });
  // The slides change order: the same slide, under its new number.
  const reordered = JSON.stringify(deck(["estimates", "untitled", "intro"]));
  expect(slidePlace(reordered, bullets)?.number).toBe(1);
});

it("names each kind of part, and a slide without a title by its layout", () => {
  const kind = (slot: SlideReference["slot"]) =>
    slidePlace(original, { slide: "estimates", slot })?.kind;
  expect([null, 0, 1, 2, 3, 4, "notes" as const].map(kind)).toEqual([
    "slide",
    "title",
    "bullets",
    "table",
    "image",
    "text",
    "notes"
  ]);
  expect(slidePlace(original, { slide: "untitled", slot: 1 })).toEqual({
    number: 3,
    title: "Endast innehåll",
    kind: "text"
  });
});

it("quotes what the part holds now", () => {
  const text = (slot: SlideReference["slot"]) =>
    slideQuoteText(original, { slide: "estimates", slot });
  expect(text(null)).toBe("Uppskattningsrunda");
  expect(text(1)).toBe("Första\nAndra");
  // A table is quoted with its header row, as a table the question bubble can draw.
  expect(text(2)).toBe("| Vecka | Aktivitet |\n| --- | --- |\n| 1 | Dialog \\| möte |");
  expect(text(3)).toBe("");
  expect(text("notes")).toBe("Säg detta");
});

it("has no place for a slide or a field that is gone", () => {
  expect(slidePlace(original, { slide: "removed", slot: null })).toBeNull();
  expect(slideQuoteText(original, { slide: "estimates", slot: 9 })).toBeNull();
  expect(slidePlace("not a model", { slide: "estimates", slot: null })).toBeNull();
});
