import { useMediaQuery } from "@astryxdesign/core/hooks";
import type { useTranslations } from "use-intl";

// Astryx anchors desktop popovers with CSS. Without that support they open
// in the viewport corner, so use the same sheet as on touch screens.
const needsSheet = globalThis.CSS?.supports?.("position-anchor", "--field") === false;
export const runChoicePresentation = needsSheet ? "bottom-sheet" : "adaptive";

export function useRunDatePresentation() {
  // The seven calendar columns can clip on touch screens and in small desktop windows.
  const compact = useMediaQuery("(pointer: coarse), (width < 30rem), (height < 30rem)");
  return needsSheet || compact ? "native" : "popover";
}

function choiceLabel({ label, value }: { label?: string; value: string }) {
  return <span className="wrap-anywhere whitespace-normal">{label ?? value}</span>;
}

/** Match the step editor. Astryx chooses a sheet or popover for the device. */
export function runChoiceProps(count: number, t: ReturnType<typeof useTranslations>) {
  return {
    presentation: runChoicePresentation,
    renderOption: choiceLabel,
    renderValue: choiceLabel,
    hasSearch: count > 8,
    searchPlaceholder: t("flow_runs_field_search"),
    emptySearchText: t("flow_runs_field_no_matches")
  } as const;
}
