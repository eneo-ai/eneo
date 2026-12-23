import type { SlidePlace, SlideReference } from "@/features/workspace/preview/slide-reference";

type Translate = (key: string, values?: Record<string, string | number>) => string;

/**
 * A slide, or a part of one, in the reader's words: "Bild 4 · Uppskattningsrunda ·
 * Punktlista". The number is the slide's place in the presentation as it is now.
 */
export function slidePlaceLabel(place: SlidePlace, t: Translate): string {
  const part =
    place.kind === "title"
      ? t("presentation_part_title")
      : place.kind === "text"
        ? t("presentation_part_text")
        : place.kind === "bullets"
          ? t("presentation_part_bullets")
          : place.kind === "table"
            ? t("presentation_part_table")
            : place.kind === "image"
              ? t("presentation_part_image")
              : place.kind === "notes"
                ? t("presentation_notes")
                : null;
  return [t("presentation_place_slide", { number: place.number }), place.title.trim(), part]
    .filter(Boolean)
    .join(" · ");
}

/**
 * What a slide reference points at when its presentation is not at hand, as
 * under a question sent earlier: the kind of part, without the slide's number.
 */
export function slideReferenceLabel(reference: SlideReference, t: Translate): string {
  return reference.slot === null
    ? t("presentation_reference_slide")
    : reference.slot === "notes"
      ? t("presentation_reference_notes")
      : t("presentation_reference_part");
}
