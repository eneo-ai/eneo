import { getLocalTimeZone, parseDate } from "@internationalized/date";

type Period = { from_date?: string; to_date?: string };

/**
 * The filters as the server takes them. The page and its address name calendar
 * days, `to_date` being the day after the last one, while the server compares
 * instants and includes both ends. The period therefore runs from the midnight
 * that starts it, where the administrator is, to the microsecond before the one
 * that ends it.
 */
export function serverFilters<Filters extends Period>(filters: Filters): Filters {
  const start = midnight(filters.from_date);
  const end = midnight(filters.to_date);
  return {
    ...filters,
    // What names no day goes as it is, for the server to read or refuse.
    // Without it the answer would hold every entry.
    from_date: start?.toISOString() ?? filters.from_date,
    to_date: end
      ? new Date(end.getTime() - 1).toISOString().replace(".999Z", ".999999Z")
      : filters.to_date
  };
}

function midnight(day: string | undefined): Date | undefined {
  try {
    return day ? parseDate(day).toDate(getLocalTimeZone()) : undefined;
  } catch {
    return undefined;
  }
}
