import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useState } from "react";

type PageQuery<T> = {
  data: T | undefined;
  isPlaceholderData: boolean;
  dataUpdatedAt: number;
  refetch: (options: { cancelRefetch: boolean }) => unknown;
};

/**
 * The last answer about a list: how many pages there are. A page that loads, or
 * cannot be read, leaves what was known, so the pager stays. The rows of another
 * list, in view while this one loads (`keepPreviousData`), say nothing about it.
 * Neither does a page that was read before the last one and is in view again from
 * the cache: it may count pages that have been found to be gone.
 */
function useLastAnswer<T>(
  list: unknown,
  { data, isPlaceholderData, dataUpdatedAt }: PageQuery<T>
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

/**
 * The pages of a list whose pages have numbers, for Astryx's `Pagination`, and the
 * way back from a page past the end: its rows are gone, or it comes from an old link.
 * `query` reads the page, with `keepPreviousData` as its `placeholderData`.
 *
 * Each page is read by itself and kept for a while. One that is in view again from
 * the cache is read again when a later answer has counted other rows.
 */
export function useNumberedPages<T>(
  query: PageQuery<T>,
  {
    list,
    page,
    countRows,
    countPages,
    turnTo
  }: {
    /** What the number of pages depends on: the filters, not the order or the page. */
    list: unknown;
    page: number;
    /** How many rows an answer says that the list has. */
    countRows: (answer: T) => number;
    /** How many pages an answer says that there are. */
    countPages: (answer: T) => number;
    /** Goes to the last page, from one past the end. */
    turnTo: (page: number) => void;
  }
) {
  const { data, isPlaceholderData, refetch } = query;
  const queryClient = useQueryClient();
  const answer = useLastAnswer(list, query);
  const lastPage = Math.max(1, answer === undefined ? 1 : countPages(answer));

  const isRead = data !== undefined && !isPlaceholderData;
  const isOutdated = isRead && answer !== undefined && countRows(data) !== countRows(answer);
  // Past the end by its own count, or by that of a page that was read later.
  const isGone = isRead && page > Math.min(lastPage, Math.max(1, countPages(data)));
  const [gone, setGone] = useState<T>();
  if (isGone && gone !== data) setGone(data);

  const catchUp = useEffectEvent(() => {
    if (isGone && page > lastPage) turnTo(lastPage);
    else if (isOutdated) void refetch({ cancelRefetch: false });
  });
  // Once for what is in view: a page that cannot be read again stays as it is.
  useEffect(() => {
    catchUp();
  }, [data, isGone, isOutdated, page, lastPage]);

  // A page past the end is not kept: there may be rows on it when someone turns to it again.
  useEffect(() => {
    if (!isGone) return;
    return () => queryClient.removeQueries({ predicate: ({ state }) => state.data === data });
  }, [queryClient, isGone, data]);

  return {
    /**
     * The last answer about the list. What is said about the whole of it comes from here, as
     * the number of pages does: the page in view may have been read earlier.
     */
    answer,
    lastPage,
    /**
     * Describe the rows actually on screen. A placeholder belongs to another page,
     * and a cached page can extend past the latest count even after a failed refresh.
     * Keep the rows and pager in both cases, but never shorten the range to fit.
     */
    visibleRange(offset: number, length: number) {
      if (!isRead || isGone || answer === undefined || length === 0) return null;
      const total = countRows(answer);
      const end = offset + length;
      return end <= total ? { start: offset + 1, end, total } : null;
    },
    /**
     * What is in view is a page past the end, also while the last page loads: that it
     * has no rows says nothing about the list.
     */
    isPastTheEnd: data !== undefined && data === gone,
    /** What is in view is this page, and it counts what the last answer counts. */
    isSettled: isRead && !isGone && !isOutdated
  };
}
