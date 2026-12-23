import type { Ref } from "react";
import { useTranslations } from "use-intl";
import { cn } from "@/lib/utils";
import type { Deck } from "./presentation";
import type { SlideArea, SlidePreview } from "./use-slide-preview";

const percent = (part: number) => `${Number((part * 100).toFixed(3))}%`;

type Props = {
  drawn: SlidePreview;
  /** What the drawing shows, for those who cannot see it. */
  alt: string;
  fields: Deck["slides"][number]["fields"];
  /** The parts that can be picked, where they stand on the slide. */
  areas: SlideArea[];
  picked: number | null;
  /** What a part is to the reader: its kind, as "Rubrik" or "Punktlista". */
  nameOf: (slot: number) => string;
  /** The part is what the reader's next question is about. */
  isAsked: (slot: number) => boolean;
  /** The part still holds what the last save refused. */
  isRefused: (slot: number) => boolean;
  /** The drawing is of an earlier state than the content: edits are being saved. */
  behind: boolean;
  onPick: (slot: number) => void;
  /** The drawing cannot be shown. */
  onError: () => void;
  ref?: Ref<HTMLDivElement>;
};

/**
 * The slide in its own shape, as wide as the panel but never so tall that the
 * part picked on it falls out of view. A part is picked where it stands.
 */
export function PresentationStage({
  drawn,
  alt,
  fields,
  areas,
  picked,
  nameOf,
  isAsked,
  isRefused,
  behind,
  onPick,
  onError,
  ref
}: Props) {
  const t = useTranslations();
  // A smaller part lies over a larger one: a title on a full-page picture can
  // be picked. The order in the page, and so for the keyboard, is the slide's.
  const layerOf = (own: SlideArea) =>
    areas.filter((area) => area.width * area.height > own.width * own.height).length;
  return (
    <div
      ref={ref}
      className="relative isolate mx-auto w-full"
      style={{
        aspectRatio: String(drawn.ratio),
        maxWidth: `calc(60dvh * ${drawn.ratio})`
      }}
    >
      <img
        src={drawn.url}
        alt={alt}
        className="bg-ax-sunken absolute inset-0 size-full"
        onError={onError}
      />
      {fields.map((item) => {
        const area = areas.find((candidate) => candidate.slot === item.slot);
        if (!area) return null;
        const text = item.text ?? item.bullets?.join(", ") ?? item.table?.[0]?.join(", ") ?? "";
        const name = nameOf(item.slot);
        const asked = isAsked(item.slot);
        return (
          <button
            key={item.slot}
            type="button"
            data-slot={item.slot}
            aria-label={t("presentation_edit_part", {
              name: text ? `${name}: ${text.slice(0, 80)}` : name
            })}
            aria-expanded={picked === item.slot}
            className={cn(
              "rounded-ax-inner hover:bg-ax-hover focus-visible:outline-ring absolute min-h-6 min-w-6 cursor-pointer outline-offset-1 hover:outline-2 focus-visible:outline-2",
              "outline-ax-accent pointer-coarse:outline-1 pointer-coarse:outline-dashed",
              (picked === item.slot || asked) && "outline-2",
              asked && picked !== item.slot && "outline-dashed",
              isRefused(item.slot) && "outline-ax-error outline-2"
            )}
            style={{
              left: percent(area.x),
              top: percent(area.y),
              width: percent(area.width),
              height: percent(area.height),
              zIndex: layerOf(area)
            }}
            onClick={() => onPick(item.slot)}
          />
        );
      })}
      {(behind || drawn.stale) && (
        // On the slide, not above it: nothing moves under the reader
        // while they type. Seen, not announced: it comes and goes with
        // every save, and the panel says when one is done.
        <p className="bg-ax-surface text-ax-text-secondary absolute inset-x-0 bottom-0 z-50 px-2 py-1 text-xs">
          {t("presentation_saved_preview")}
        </p>
      )}
    </div>
  );
}
