import { Text } from "@astryxdesign/core/Text";
import { useLocale, useTranslations } from "use-intl";
import { formatCalendarDate } from "@/lib/calendar-date";
import { displayRunNumber, type FieldValue } from "./run-contract";
import type { RunFormField } from "./runs-api";

export function RunAnswer({ field, value }: { field: RunFormField | null; value: FieldValue }) {
  const locale = useLocale();
  const t = useTranslations();
  if (Array.isArray(value)) {
    return (
      <ul className="m-0 list-disc space-y-1 ps-4 wrap-anywhere">
        {value.map((item, index) => (
          <li key={index}>{item}</li>
        ))}
      </ul>
    );
  }
  if (value !== value.trim()) {
    return (
      <>
        <span className="wrap-anywhere whitespace-break-spaces">{value}</span>
        <Text type="supporting" display="block" textWrap="wrap">
          {value.trim()
            ? t("flow_runs_answer_outer_whitespace")
            : t("flow_runs_answer_only_whitespace", { count: value.length })}
        </Text>
      </>
    );
  }
  return (
    <span className="wrap-anywhere whitespace-break-spaces">
      {field?.type === "date"
        ? formatCalendarDate(value, locale, { dateStyle: "long" })
        : field?.type === "number"
          ? displayRunNumber(value, locale)
          : value}
    </span>
  );
}
