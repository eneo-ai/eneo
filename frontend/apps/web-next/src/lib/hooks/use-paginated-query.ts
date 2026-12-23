import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { CursorPage } from "@/lib/api/pagination";

/**
 * Page-by-page navigation over a cursor-paginated endpoint. Keeps a stack of
 * visited cursors so "previous" works without the backend's previous_cursor.
 * Reset (e.g. on filter change) by changing the queryKey.
 */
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
  // The stack is bound to the queryKey: when the key changes (filter change),
  // pagination restarts from the first page.
  const keyHash = JSON.stringify(queryKey);
  const [pages, setPages] = useState<{ key: string; stack: string[] }>({
    key: keyHash,
    stack: []
  });
  const cursorStack = pages.key === keyHash ? pages.stack : [];
  const cursor = cursorStack[cursorStack.length - 1];

  const query = useQuery({
    queryKey: [...queryKey, { cursor, limit }],
    queryFn: () => fetchPage({ cursor, limit }),
    placeholderData: keepPreviousData,
    enabled
  });

  const nextCursor = query.data?.next_cursor ?? undefined;
  // While a page loads, the page before it is still shown, and its cursor leads
  // to the page that is loading, not to the one after.
  const canContinue = nextCursor !== undefined && !query.isPlaceholderData;

  return {
    ...query,
    items: query.data?.items ?? [],
    totalCount: query.data?.total_count,
    page: cursorStack.length + 1,
    hasNextPage: nextCursor !== undefined,
    hasPreviousPage: cursorStack.length > 0,
    nextPage: () => {
      if (canContinue) setPages({ key: keyHash, stack: [...cursorStack, nextCursor] });
    },
    previousPage: () => setPages({ key: keyHash, stack: cursorStack.slice(0, -1) }),
    resetPages: () => setPages({ key: keyHash, stack: [] })
  };
}
