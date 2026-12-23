import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { CursorPage } from "@/lib/api/pagination";

/**
 * The page someone is on in a cursor-paged list, for Astryx's `Pagination`.
 * Another `list` (its filters changed) starts at its first page. The query that
 * reads the page at `cursor` keeps the one before it in view
 * (`keepPreviousData`); `pager(query)` is what the pager shows.
 *
 * Where a page starts is remembered once it has been seen, so turning a page
 * never takes the pager, and the focus in it, away: not while the page loads,
 * and not when it cannot be read.
 */
export function useCursorPages(list: unknown) {
  const key = JSON.stringify(list);
  const [kept, setKept] = useState<{
    key: string;
    /** The cursor of each page seen, in order; the first page has none. */
    starts: (string | undefined)[];
    page: number;
  }>({ key, starts: [undefined], page: 1 });
  const { starts, page } = kept.key === key ? kept : { starts: [undefined], page: 1 };

  return {
    cursor: starts[page - 1],
    pager(read: { data?: { next_cursor?: string | null }; isPlaceholderData: boolean }) {
      const shownNext = read.data?.next_cursor ?? undefined;
      // The cursor in view while a page loads leads to that page, not to the one after it.
      const next = read.data && !read.isPlaceholderData ? shownNext : starts[page];
      return {
        page,
        hasNextPage: next !== undefined,
        isPaged: starts.length > 1 || shownNext !== undefined,
        /** The page before or after the current one, or the first. */
        turnTo(to: number) {
          if (to <= page) setKept({ key, starts, page: to });
          else if (next !== undefined)
            setKept({ key, starts: [...starts.slice(0, page), next], page: page + 1 });
        }
      };
    }
  };
}

/** A cursor-paged list, one page at a time, with its pager (`useCursorPages`). */
export function usePaginatedQuery<TItem>({
  queryKey,
  fetchPage,
  limit = 50,
  enabled = true
}: {
  queryKey: readonly unknown[];
  fetchPage: (params: { cursor?: string; limit: number }) => Promise<CursorPage<TItem>>;
  limit?: number;
  /** False while the page shows something else in the list's place. */
  enabled?: boolean;
}) {
  const { cursor, pager } = useCursorPages(queryKey);
  const query = useQuery({
    queryKey: [...queryKey, { cursor, limit }],
    queryFn: () => fetchPage({ cursor, limit }),
    placeholderData: keepPreviousData,
    enabled
  });
  return {
    ...query,
    items: query.data?.items ?? [],
    totalCount: query.data?.total_count,
    ...pager(query)
  };
}
