import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { CursorPage } from "@/lib/api/pagination";

type Page = { items: unknown[]; next_cursor?: string | null };

type Pages = {
  list: string;
  /** Where each page known so far starts, in order; the first needs no cursor. */
  starts: (string | undefined)[];
  page: number;
  /** Whether the list has had more than one page since it was opened. */
  isPaged: boolean;
  /** The last page someone was led back from, since it had no rows. */
  emptied?: { answer: Page; start: string; readAt: number };
};

const firstPage = (list: string): Pages => ({
  list,
  starts: [undefined],
  page: 1,
  isPaged: false
});

/**
 * A paged query's `placeholderData`: the page someone leaves stays in view while
 * the next one loads. An empty one does not, as it would say that there is nothing
 * in a list that is still on its way.
 */
export function keepPreviousPage<TPage extends { items: unknown[] }>(previous?: TPage) {
  return previous?.items.length ? previous : undefined;
}

/**
 * The page someone is on in a cursor-paged list, for Astryx's `Pagination`.
 * Another `list` (its filters changed) starts at its first page. The query that
 * reads the page at `cursor` keeps the one before it in view
 * (`keepPreviousPage`); `pager(query)`, called while rendering, is what the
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
  const { starts, page, emptied } = pages;

  const queryClient = useQueryClient();
  useEffect(() => {
    if (!emptied) return;
    // Kept in the cache, an emptied page would lead back at once whoever turns to it
    // later, also when there are rows on it again.
    queryClient.removeQueries({ predicate: ({ state }) => state.data === emptied.answer });
    // The page before it still says that it leads there, and may be fresh in the cache.
    void queryClient.invalidateQueries({
      predicate: ({ state }) => (state.data as Page | null)?.next_cursor === emptied.start
    });
  }, [queryClient, emptied]);

  return {
    cursor: starts[page - 1],
    pager({
      data,
      isPlaceholderData,
      dataUpdatedAt
    }: {
      data?: Page;
      isPlaceholderData: boolean;
      dataUpdatedAt: number;
    }) {
      // The page someone is on knows where the next one starts. While it loads, the
      // page before it is in view, and what was known stays.
      if (data && !isPlaceholderData) {
        // Unless it was read before that page turned out to be empty.
        const isOutdated =
          emptied !== undefined &&
          data.next_cursor === emptied.start &&
          dataUpdatedAt < emptied.readAt;
        const next = isOutdated ? undefined : data.next_cursor;
        const known = starts.slice(0, page);
        const start = starts[page - 1];
        if (!next && data.items.length === 0 && start !== undefined) {
          // Its rows have left the list since it was opened: the page before is the last.
          setKept({
            ...pages,
            starts: known.slice(0, -1),
            page: page - 1,
            emptied: { answer: data, start, readAt: dataUpdatedAt }
          });
        } else if (next && next !== starts[page]) {
          setKept({ ...pages, starts: [...known, next], isPaged: true });
        } else if (!next && starts.length > page) {
          setKept({ ...pages, starts: known });
        }
      }
      return {
        page,
        hasNextPage: starts[page] !== undefined,
        isPaged: pages.isPaged,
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
    placeholderData: keepPreviousPage,
    enabled
  });
  return {
    ...query,
    items: query.data?.items ?? [],
    totalCount: query.data?.total_count,
    ...pager(query)
  };
}
