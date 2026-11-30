import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { useLocale, useTranslations } from "use-intl";
import { Collapsible } from "@/components/astryx/collapsible";
import type { StatedContext } from "@/lib/chat/types";
import { PANEL_COLLAPSIBLE_CLASS } from "./activity-steps";

/**
 * What the turn told the model about the present: the date, the local time
 * and the time zone, exactly the values the backend put in the prompt. Shown
 * above an answer's steps so the reader can check them, the way a tool call's
 * arguments can be checked. The zone is the deployment's, not the reader's, so
 * a reader somewhere else is told what their own device shows.
 */

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

/** The stated date written out in the reader's language, in the stated zone. */
export function writtenDate(context: StatedContext, locale: string): string {
  try {
    return new Intl.DateTimeFormat(locale, {
      weekday: "long",
      year: "numeric",
      month: "long",
      day: "numeric",
      timeZone: context.time_zone
    }).format(new Date(context.at));
  } catch {
    // A zone this browser does not know: the date as it was stated.
    return context.date;
  }
}

/**
 * What the reader's device shows for the same instant, when that differs from
 * what the model was told; null when they agree.
 */
function deviceReading(context: StatedContext, locale: string): string | null {
  const at = new Date(context.at);
  if (Number.isNaN(at.getTime())) return null;
  const date = `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`;
  const time = `${pad(at.getHours())}:${pad(at.getMinutes())}`;
  const sameDate = date === context.date;
  if (sameDate && (context.time === null || time === context.time)) return null;
  return new Intl.DateTimeFormat(
    locale,
    sameDate ? { timeStyle: "short" } : { dateStyle: "medium", timeStyle: "short" }
  ).format(at);
}

/** One line for a tooltip: "måndag 30 november 2026 08:34, Europe/Stockholm". */
export function statedContextSummary(context: StatedContext, locale: string): string {
  const day = writtenDate(context, locale);
  return `${context.time === null ? day : `${day} ${context.time}`}, ${context.time_zone}`;
}

export function StatedContextDetails({ context }: { context: StatedContext }) {
  const t = useTranslations();
  const locale = useLocale();
  const device = deviceReading(context, locale);

  return (
    <div className={PANEL_COLLAPSIBLE_CLASS}>
      {/* Open from the start: it is three short rows, and the button under
          an answer opens the panel to read exactly this. */}
      <Collapsible trigger={t("chat_context_title")} chevronPosition="start" defaultIsOpen>
        <div className="flex flex-col gap-2">
          {/* The panel's small type: the list's own labels are sized for a page. */}
          <div className="text-[12px] [&_.astryx-metadata-list-item]:text-[12px] [&_.astryx-metadata-list-item_*]:text-[12px]">
            <MetadataList label={{ position: "start", width: 72 }}>
              <MetadataListItem label={t("chat_context_date")}>
                {t("chat_context_date_value", {
                  date: writtenDate(context, locale),
                  week: context.iso_week
                })}
              </MetadataListItem>
              {context.time !== null && (
                <MetadataListItem label={t("chat_context_time")}>{context.time}</MetadataListItem>
              )}
              <MetadataListItem label={t("chat_context_time_zone")}>
                {`${context.time_zone} (${context.utc_offset})`}
              </MetadataListItem>
            </MetadataList>
          </div>
          {device !== null && (
            <p className="text-ax-text-secondary text-[12.5px]">
              {t("chat_context_device_differs", { time: device })}
            </p>
          )}
        </div>
      </Collapsible>
    </div>
  );
}
