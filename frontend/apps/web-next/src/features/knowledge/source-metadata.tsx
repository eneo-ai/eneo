import { useLocale, useTranslations } from "use-intl";
import type { Schema } from "@/lib/api/models";

/**
 * A property the source system keeps about a document, e.g. a SharePoint
 * library column such as "Dokumenttyp: Rutin", in the source's column order.
 */
export type SourceMetadataEntry = Schema<"SourceMetadataEntry">;

/** Date-only columns arrive as midnight UTC; show the day as written, not shifted to local time. */
const DATE_ONLY = /^(\d{4}-\d{2}-\d{2})T00:00:00(?:\.0+)?(?:Z|\+00:00)$/;

export function formatSourceMetadataValue(
  entry: SourceMetadataEntry,
  options: { locale: string; yes: string; no: string }
): string {
  const values = Array.isArray(entry.value) ? entry.value : [entry.value];
  return values
    .map((value) => {
      switch (entry.kind) {
        case "date": {
          const dateOnly = DATE_ONLY.exec(value);
          if (dateOnly?.[1]) return dateOnly[1];
          const date = new Date(value);
          return Number.isNaN(date.getTime())
            ? value
            : date.toLocaleString(options.locale, { dateStyle: "medium", timeStyle: "short" });
        }
        case "boolean":
          return value.trim().toLowerCase() === "true" ? options.yes : options.no;
        default:
          return value;
      }
    })
    .filter((value) => value.length > 0)
    .join(", ");
}

/** Mark literal, case-insensitive matches in file names, column labels and values. */
export function HighlightedText({ text, query }: { text: string; query: string }) {
  if (!query) return text;
  const pattern = query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return text.split(new RegExp(`(${pattern})`, "gi")).map((part, i) =>
    i % 2 ? (
      <mark key={i} className="bg-ax-warning-muted text-ax-text rounded-sm font-semibold">
        {part}
      </mark>
    ) : (
      part
    )
  );
}

/** A document's source properties as a description list; nothing when it has none. */
export function SourceMetadataList({
  entries,
  inline = false,
  highlight = ""
}: {
  entries: readonly SourceMetadataEntry[];
  inline?: boolean;
  highlight?: string;
}) {
  const t = useTranslations();
  const locale = useLocale();
  if (entries.length === 0) return null;
  const options = { locale, yes: t("yes"), no: t("no") };
  return (
    <dl
      aria-label={t("source_metadata_label")}
      className={
        inline
          ? "mt-1 flex min-w-0 flex-wrap gap-x-3 gap-y-1 text-xs"
          : "grid grid-cols-[fit-content(45%)_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm"
      }
    >
      {entries.map((entry) => (
        <div key={entry.name} className={inline ? "flex max-w-full flex-wrap gap-x-1" : "contents"}>
          <dt className="text-ax-text-secondary wrap-anywhere">
            <HighlightedText text={entry.label} query={highlight} />
            {inline && ":"}
          </dt>
          <dd className="min-w-0 wrap-anywhere">
            <HighlightedText text={formatSourceMetadataValue(entry, options)} query={highlight} />
          </dd>
        </div>
      ))}
    </dl>
  );
}
