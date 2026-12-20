import type { useTranslations } from "use-intl";

function choiceLabel({ label, value }: { label?: string; value: string }) {
  return <span className="wrap-anywhere whitespace-normal">{label ?? value}</span>;
}

/** Match the step editor. Astryx chooses a sheet or popover for the device. */
export function runChoiceProps(count: number, t: ReturnType<typeof useTranslations>) {
  return {
    presentation: "adaptive" as const,
    renderOption: choiceLabel,
    renderValue: choiceLabel,
    hasSearch: count > 8,
    searchPlaceholder: t("flow_runs_field_search"),
    emptySearchText: t("flow_runs_field_no_matches")
  };
}
