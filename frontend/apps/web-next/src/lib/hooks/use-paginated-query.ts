import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { CursorPage } from "@/lib/api/pagination";

type Pages = {
  list: string;
  /** Where each page known so far starts, in order; the first needs no cursor. */
  starts: (string | undefined)[];
  page: number;
  /** Whether the list has had more than one page since it was opened. */
  isPaged: boolean;
};

const firstPage = (list: string): Pages => ({
  list,
  starts: [undefined],
  page: 1,
  isPaged: false
});

/**
 * The page someone is on in a cursor-paged list, for Astryx's `Pagination`.
 * Another `list` (its filters changed) starts at its first page. The query that
 * reads the page at `cursor` keeps the one before it in view
 * (`keepPreviousData`); `pager(query)`, called while rendering, is what the
 * pager shows.
 *
 * Nothing but another list takes the pager, and the focus in it, away: not a
 * page that loads or cannot be read, and not a refresh that leaves one page.
 */
export function useCursorPages(list: unknown) {
  const key = JSON.stringify(list);
  const [kept, setKept] = useState(() => firstPage(key));
  const pages = kept.list === key ? kept : firstPage(key);
  if (pages !== kept) setKept(pages);
  const { starts, page } = pages;

  return {
    cursor: starts[page - 1],
    pager(read: { data?: { next_cursor?: string | null }; isPlaceholderData: boolean }) {
      const next = read.data?.next_cursor ?? undefined;
      // The page someone is on knows where the next one starts. While it loads, the
      // page before it is in view, and what was known stays.
      if (read.data && !read.isPlaceholderData && next !== starts[page]) {
        const known = starts.slice(0, page);
        setKept(
          next === undefined
            ? { ...pages, starts: known }
            : { ...pages, starts: [...known, next], isPaged: true }
        );
      }
      return {
        page,
        hasNextPage: starts[page] !== undefined,
        isPaged: pages.isPaged || next !== undefined,
        /** To a page that is known: the next one, or any before it. */
        turnTo(to: number) {
          if (to <= starts.length) setKept({ ...pages, page: to });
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
