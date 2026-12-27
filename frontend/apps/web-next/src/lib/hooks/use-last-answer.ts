import { useState } from "react";

/**
 * The last answer about a list whose pages have numbers, for its pager: how many
 * pages there are. `list` is what that depends on: the filters, not the order or
 * the page. A page that loads, or cannot be read, leaves what was known, so the
 * pager stays. The rows of another list, in view while this one loads
 * (`keepPreviousData`), say nothing about it. Neither does a page that was read
 * before the last one and is in view again from the cache: it may count pages that
 * have been found to be gone.
 */
export function useLastAnswer<T>(
  list: unknown,
  {
    data,
    isPlaceholderData,
    dataUpdatedAt
  }: { data: T | undefined; isPlaceholderData: boolean; dataUpdatedAt: number }
): T | undefined {
  const key = JSON.stringify(list);
  const [kept, setKept] = useState<{ key: string; answer: T | undefined; readAt: number }>();
  const known = kept?.key === key ? kept : { key, answer: undefined, readAt: 0 };
  const isLast = data !== undefined && !isPlaceholderData && dataUpdatedAt >= known.readAt;
  const last = isLast ? { key, answer: data, readAt: dataUpdatedAt } : known;
  if (kept?.key !== key || kept.answer !== last.answer || kept.readAt !== last.readAt) {
    setKept(last);
  }
  return last.answer;
}
