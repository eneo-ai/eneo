// @vitest-environment jsdom
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { act, waitFor } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { renderHookInApp } from "@/test/render";
import { useNumberedPages } from "./use-numbered-pages";

type View = { list?: string; pages?: number; readAt?: number; stoodIn?: boolean };

/** What a pager knows after each of the pages has been in view, in turn. */
function known(...views: View[]) {
  const queries = views.map(({ list = "a", pages, readAt = 0, stoodIn = false }) => ({
    list,
    data: pages === undefined ? undefined : { pages },
    dataUpdatedAt: readAt,
    isPlaceholderData: stoodIn,
    refetch: () => {}
  }));
  let inView = queries[0]!;
  const { result, rerender } = renderHookInApp(() =>
    useNumberedPages(inView, {
      list: inView.list,
      page: 1,
      countRows: ({ pages }) => pages,
      countPages: ({ pages }) => pages,
      pageRows: () => ({ offset: 0, length: 1 }),
      turnTo: () => {}
    })
  );
  return queries.map((query) => {
    inView = query;
    rerender();
    return result.current.summary?.pages;
  });
}

/** A list with as many rows as `server.rows` when a page is asked for. */
function show({
  rows,
  page: opened,
  pageSize = 2
}: {
  rows: number;
  page: number;
  pageSize?: number;
}) {
  const server = { rows, asked: [] as number[], fails: false };
  let gate: Promise<unknown> = Promise.resolve();
  const view = renderHookInApp(() => {
    const [page, setPage] = useState(opened);
    const query = useQuery({
      queryKey: ["list", page],
      queryFn: async () => {
        server.asked.push(page);
        const count = server.rows;
        await gate;
        if (server.fails) throw new Error("offline");
        const items = Array.from({ length: count }, (_, index) => index + 1);
        return { count, items: items.slice((page - 1) * pageSize, page * pageSize) };
      },
      placeholderData: keepPreviousData
    });
    const { lastPage, hideData, isSettled, summary } = useNumberedPages(query, {
      list: "a",
      page,
      countRows: ({ count }) => count,
      countPages: ({ count }) => Math.ceil(count / pageSize),
      pageRows: ({ items }) => ({ offset: (page - 1) * pageSize, length: items.length }),
      turnTo: setPage
    });
    return {
      page,
      setPage,
      items: query.data?.items,
      lastPage,
      hideData,
      isSettled,
      total: summary?.count
    };
  });
  return {
    server,
    inView: () => {
      const { page, items, lastPage, hideData } = view.result.current;
      return { page, items, lastPage, hideData };
    },
    isSettled: () => view.result.current.isSettled,
    displayedTotal: () => view.result.current.total,
    shows: (items: number[]) => waitFor(() => expect(view.result.current.items).toEqual(items)),
    turnTo: (page: number) => act(() => view.result.current.setPage(page)),
    /** The page is read again while another one may be in view. */
    refresh: (page: number) =>
      act(() => view.queryClient.refetchQueries({ queryKey: ["list", page] })),
    /** Holds back the answers from now on. */
    hold() {
      let release!: (value?: unknown) => void;
      gate = new Promise((resolve) => (release = resolve));
      return () =>
        act(async () => {
          gate = Promise.resolve();
          release();
        });
    }
  };
}

/** So that what is read from now on has a later time than what was read before. */
const aMoment = () => new Promise((resolve) => setTimeout(resolve, 5));

describe("useNumberedPages", () => {
  it("goes by the page that was read last, also when one from before it is in view again", () => {
    expect(
      known(
        { pages: 2, readAt: 10 },
        // The next page: the list has become shorter.
        { pages: 1, readAt: 20 },
        // Back to the first one, as it was read then, and once it has been read again.
        { pages: 2, readAt: 10 },
        { pages: 3, readAt: 30 }
      )
    ).toEqual([2, 1, 1, 3]);
  });

  it("keeps what was known while a page loads or cannot be read", () => {
    expect(known({ pages: 2, readAt: 10 }, {}, { pages: 9, stoodIn: true })).toEqual([2, 2, 2]);
  });

  it("knows nothing of another list until that has been read, and starts over when it is back", () => {
    expect(
      known(
        { list: "a", pages: 2, readAt: 20 },
        { list: "b", pages: 2, stoodIn: true },
        { list: "b", pages: 5, readAt: 10 },
        { list: "a", pages: 2, readAt: 5 }
      )
    ).toEqual([2, undefined, 5, 2]);
  });

  it("goes from a page past the end to the last one, and says so until that is there", async () => {
    const list = show({ rows: 3, page: 9 });
    await waitFor(() => expect(list.server.asked).toEqual([9]));
    const release = list.hold();
    await waitFor(() => expect(list.server.asked).toEqual([9, 2]));
    expect(list.inView()).toEqual({ page: 2, items: [], lastPage: 2, hideData: true });
    await release();
    await list.shows([3]);
    expect(list.inView()).toEqual({ page: 2, items: [3], lastPage: 2, hideData: false });
  });

  it("says that a list is empty, not that it loads, when it has no pages at all", async () => {
    const list = show({ rows: 0, page: 1 });
    await list.shows([]);
    expect(list.inView()).toEqual({ page: 1, items: [], lastPage: 1, hideData: false });
  });

  it("reads a page that was past the end again once the list has grown to it", async () => {
    const list = show({ rows: 2, page: 2 });
    await waitFor(() => expect(list.server.asked).toEqual([2]));
    list.server.rows = 3;
    await list.shows([1, 2]);
    expect(list.inView()).toEqual({ page: 1, items: [1, 2], lastPage: 2, hideData: false });

    const release = list.hold();
    list.turnTo(2);
    // As with any other page, the one before it stays in view while it loads.
    expect(list.inView()).toEqual({ page: 2, items: [1, 2], lastPage: 2, hideData: false });
    await release();
    await list.shows([3]);
    expect(list.server.asked).toEqual([2, 1, 2]);
  });

  it("reads such a page again also when it was read while another one was in view", async () => {
    const list = show({ rows: 3, page: 1 });
    await list.shows([1, 2]);
    // The last row leaves, and the second page is left before it has answered.
    list.server.rows = 2;
    const release = list.hold();
    list.turnTo(2);
    list.turnTo(1);
    await release();
    // A later answer than that counts rows on the second page again.
    await aMoment();
    list.server.rows = 5;
    await list.refresh(1);
    await waitFor(() => expect(list.inView().lastPage).toBe(3));

    list.turnTo(2);
    await list.shows([3, 4]);
    expect(list.inView()).toEqual({ page: 2, items: [3, 4], lastPage: 3, hideData: false });
    expect(list.server.asked).toEqual([1, 2, 1, 2]);
  });

  it.each([
    { page: 1, before: 101, after: 99, remaining: 99 },
    { page: 2, before: 201, after: 110, remaining: 10 }
  ])(
    "withholds the total on a full cached page $page when $before rows shrink to $after",
    async ({ page, before, after, remaining }) => {
      const list = show({ rows: before, page, pageSize: 100 });
      await waitFor(() => expect(list.displayedTotal()).toBe(before));
      list.server.rows = after;
      list.turnTo(page + 1);
      // The next page is gone. Hold the refresh of the one we just left.
      const release = list.hold();
      await waitFor(() => expect(list.server.asked).toEqual([page, page + 1, page]));
      expect(list.inView().items).toHaveLength(100);
      expect(list.inView().lastPage).toBe(page);
      expect(list.displayedTotal()).toBeUndefined();
      await release();
      await waitFor(() => expect(list.displayedTotal()).toBe(after));
      expect(list.inView().items).toHaveLength(remaining);
    }
  );

  it("reads a page again when a later answer counts other rows, on as many pages", async () => {
    const list = show({ rows: 3, page: 1 });
    await list.shows([1, 2]);
    await aMoment();
    list.server.rows = 4;
    list.turnTo(2);
    await list.shows([3, 4]);

    const release = list.hold();
    list.turnTo(1);
    expect(list.inView().items).toEqual([1, 2]);
    expect(list.isSettled()).toBe(false);
    await release();
    await waitFor(() => expect(list.isSettled()).toBe(true));
    expect(list.server.asked).toEqual([1, 2, 1]);

    // They count the same now.
    list.turnTo(2);
    expect(list.inView().items).toEqual([3, 4]);
    expect(list.isSettled()).toBe(true);
    await aMoment();
    expect(list.server.asked).toEqual([1, 2, 1]);
  });

  it("asks once for such a page when it cannot be read, and again the next time", async () => {
    const list = show({ rows: 3, page: 1 });
    await list.shows([1, 2]);
    await aMoment();
    list.server.rows = 4;
    list.turnTo(2);
    await list.shows([3, 4]);
    list.server.fails = true;
    list.turnTo(1);
    await waitFor(() => expect(list.server.asked).toEqual([1, 2, 1]));
    await act(aMoment);
    expect(list.inView().items).toEqual([1, 2]);
    expect(list.isSettled()).toBe(false);
    expect(list.server.asked).toEqual([1, 2, 1]);

    list.turnTo(2);
    list.turnTo(1);
    await waitFor(() => expect(list.server.asked).toEqual([1, 2, 1, 1]));
  });
});
