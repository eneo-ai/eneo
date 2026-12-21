import { useLocale } from "use-intl";
import { formatCalendarDate } from "@/lib/calendar-date";
import { displayRunNumber, type FieldValue } from "./run-contract";
import type { RunFormField } from "./runs-api";

export function RunAnswer({ field, value }: { field: RunFormField | null; value: FieldValue }) {
  const locale = useLocale();
  if (Array.isArray(value)) {
    return (
      <ul className="m-0 list-disc space-y-1 ps-4 wrap-anywhere">
        {value.map((item, index) => (
          <li key={index}>{item}</li>
        ))}
      </ul>
    );
  }
  return (
    <span className="wrap-anywhere">
      {field?.type === "date"
        ? formatCalendarDate(value, locale, { dateStyle: "long" })
        : field?.type === "number"
          ? displayRunNumber(value, locale)
          : value}
    </span>
  );
}
