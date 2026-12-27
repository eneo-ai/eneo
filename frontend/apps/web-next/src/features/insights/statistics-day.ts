import type { QueryClient } from "@tanstack/react-query";
import { useAppContext } from "@/components/providers/app-context";
import { browserApi } from "@/lib/api/browser";
import { readCached } from "@/lib/api/query";
import { sessionQueries } from "@/lib/api/session";
import type { IsoDate } from "@/lib/calendar-date";

/*
 * Statistics count the installation's days (`default_timezone`), so that a
 * period is the same days for everyone, wherever they are. Which day is today,
 * and which day and hour an instant belongs to, is therefore read here and not
 * from the viewer's clock.
 */

/** A clock in `timeZone`: the date and the hour (0–23) it shows at an instant. */
export function clockIn(timeZone: string): (instant: Date) => { date: IsoDate; hour: number } {
  const format = new Intl.DateTimeFormat("en", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    hourCycle: "h23"
  });
  return (instant) => {
    const { year, month, day, hour } = Object.fromEntries(
      format.formatToParts(instant).map(({ type, value }) => [type, value])
    );
    return { date: `${year}-${month}-${day}` as IsoDate, hour: Number(hour) };
  };
}

/** Today's date where the installation is. */
export function useStatisticsToday(): IsoDate {
  const { settings } = useAppContext();
  return clockIn(settings.default_timezone)(new Date()).date;
}

/** Today's date where the installation is, for a route loader. */
export async function readStatisticsToday(queryClient: QueryClient): Promise<IsoDate> {
  const settings = await readCached(queryClient, sessionQueries(browserApi).settings);
  return clockIn(settings.default_timezone)(new Date()).date;
}
