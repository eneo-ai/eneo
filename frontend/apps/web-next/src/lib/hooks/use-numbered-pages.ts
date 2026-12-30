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
 * the cache is read again when a later answer reports different totals.
 */
export function useNumberedPages<T>(
  query: PageQuery<T>,
  {
    list,
    page,
    countRows,
    sameTotals,
    countPages,
    pageRows,
    turnTo
  }: {
    /** What the number of pages depends on: the filters, not the order or the page. */
    list: unknown;
    page: number;
    /** How many rows an answer says that the list has. */
    countRows: (answer: T) => number;
    /** Additional list totals that must agree even when the row count hasn't changed. */
    sameTotals?: (cached: T, latest: T) => boolean;
    /** How many pages an answer says that there are. */
    countPages: (answer: T) => number;
    /** The actual rows returned, before reconciling them with any later count. */
    pageRows: (answer: T) => { offset: number; length: number };
    /** Goes to the last page, from one past the end. */
    turnTo: (page: number) => void;
  }
) {
  const { data, isPlaceholderData, refetch } = query;
  const queryClient = useQueryClient();
  const answer = useLastAnswer(list, query);
  const lastPage = Math.max(1, answer === undefined ? 1 : countPages(answer));

  const isRead = data !== undefined && !isPlaceholderData;
  const total = answer === undefined ? undefined : countRows(answer);
  const isOutdated =
    isRead &&
    answer !== undefined &&
    (countRows(data) !== total || sameTotals?.(data, answer) === false);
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

  const rows = data === undefined ? undefined : pageRows(data);
  // An old empty page isn't evidence of an empty list. Let the query boundary
  // handle the read and any failure as it would if there were no cached page.
  const hideData =
    isGone ||
    (isPlaceholderData && data === gone) ||
    (rows?.length === 0 && (isPlaceholderData || isOutdated));

  // A nonempty cached page stays visible. Its last row must fit the latest
  // total before we can print that total anywhere alongside it, even in a tab.
  const end = rows ? rows.offset + rows.length : 0;
  const canShowTotal = !hideData && total !== undefined && end <= total;
  const range =
    isRead && canShowTotal && rows && rows.length > 0
      ? { start: rows.offset + 1, end, total }
      : null;

  return {
    /** The pager follows the latest answer even when its total cannot be displayed. */
    lastPage,
    summary: canShowTotal ? answer : undefined,
    range,
    hideData,
    isSettled: isRead && canShowTotal && !isOutdated
  };
}
