import type { useTranslations } from "use-intl";

// Astryx anchors desktop popovers with CSS. Without that support they open
// in the viewport corner, so use the same sheet as on touch screens.
const needsSheet = globalThis.CSS?.supports?.("position-anchor", "--field") === false;
export const runChoicePresentation = needsSheet ? "bottom-sheet" : "adaptive";
// The seven 44px columns in the calendar sheet clip on narrow phones.
export const runDatePresentation = needsSheet ? "native" : "adaptive-native";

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
