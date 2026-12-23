import { IconButton } from "@astryxdesign/core/IconButton";
import { Selector } from "@astryxdesign/core/Selector";
import { ChevronLeft, ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import { useTranslations } from "use-intl";
import type { Deck } from "./presentation";
import { slideTitle } from "./slide-reference";

type Props = {
  deck: Deck;
  /** The slide on show, counted from 0. */
  index: number;
  /** Where that is in the presentation, in words. */
  position: string;
  /** The id of the slide the reader's next question is about. */
  askedSlide?: string;
  onNavigate: (index: number) => void;
  /** What can be done with the slide on show, on the same row as the steps. */
  children: ReactNode;
};

/** Which slide is on show: a list of them all, and a step back or forward. */
export function PresentationNavigation({
  deck,
  index,
  position,
  askedSlide,
  onNavigate,
  children
}: Props) {
  const t = useTranslations();
  return (
    <>
      <Selector
        label={t("presentation_slides")}
        width="100%"
        value={deck.slides[index]!.id}
        options={deck.slides.map((item, i) => ({
          value: item.id,
          label:
            `${i + 1} · ${slideTitle(deck, item) || item.id}` +
            (askedSlide === item.id ? ` (${t("presentation_in_question_short")})` : "")
        }))}
        onChange={(id) => onNavigate(deck.slides.findIndex((item) => item.id === id))}
      />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1">
          <IconButton
            label={t("presentation_previous")}
            icon={<ChevronLeft />}
            variant="ghost"
            size="sm"
            isDisabled={index === 0}
            onClick={() => onNavigate(index - 1)}
          />
          <span aria-live="polite" className="text-ax-text-secondary text-sm tabular-nums">
            {position}
          </span>
          <IconButton
            label={t("presentation_next")}
            icon={<ChevronRight />}
            variant="ghost"
            size="sm"
            isDisabled={index === deck.slides.length - 1}
            onClick={() => onNavigate(index + 1)}
          />
        </div>
        <div className="flex flex-wrap items-center gap-2">{children}</div>
      </div>
    </>
  );
}
