// @vitest-environment jsdom
import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { renderHookInApp } from "@/test/render";
import { usePaginatedQuery } from "./use-paginated-query";

/** A list of three pages with one item each, and ways to hold back or fail the answers. */
function show() {
  const after: Record<string, string | null> = { first: "second", second: "third", third: null };
  const emptied = new Set<string>();
  let gate: Promise<unknown> = Promise.resolve();
  let gated: string | undefined;
  let failing = false;
  let list = "a";
  const read: string[] = [];
  const view = renderHookInApp(() =>
    usePaginatedQuery<string>({
      queryKey: ["list", list],
      fetchPage: async ({ cursor = "first" }) => {
        read.push(cursor);
        if (!gated || gated === cursor) await gate;
        if (failing) throw new Error("away");
        const items = emptied.has(cursor) ? [] : [`${list}:${cursor}`];
        return { items, total_count: 3, next_cursor: after[cursor] };
      }
    })
  );
  const pager = () => {
    const { page, isPaged, hasNextPage } = view.result.current;
    return { page, isPaged, hasNextPage };
  };
  return {
    after,
    pager,
    read,
    /** The rows from the page at `cursor` on leave the list. */
    end(cursor: string, before: string) {
      emptied.add(cursor);
      after[cursor] = null;
      after[before] = null;
    },
    /** There are rows on the page at `cursor` again. */
    fill(cursor: string, before: string) {
      emptied.delete(cursor);
      after[before] = cursor;
    },
    items: () => view.result.current.items,
    /** Whether the hook knows of no page to show: neither rows, nor that there are none. */
    isLoading: () => view.result.current.isPending,
    async shows(item: string) {
      await waitFor(() => expect(view.result.current.items).toEqual([item]));
      return pager();
    },
    turn: (by: 1 | -1) =>
      act(() => view.result.current.turnTo(Math.max(1, view.result.current.page + by))),
    /** Pages that have been out of view for a while are no longer kept. */
    forget: () => view.queryClient.removeQueries({ type: "inactive" }),
    /** The page in view is read again, as it is every few seconds in some lists. */
    refresh: () => act(() => view.queryClient.refetchQueries({ type: "active" })),
    fail(next: boolean) {
      failing = next;
    },
    failed: () => waitFor(() => expect(view.result.current.isError).toBe(true)),
    changeList(next: string) {
      list = next;
      view.rerender();
    },
    /** Holds back every answer, or only the one of the page at `cursor`. */
    hold(cursor?: string) {
      let release!: (value?: unknown) => void;
      gated = cursor;
      gate = new Promise((resolve) => (release = resolve));
      return () => act(async () => release());
    }
  };
}

describe("usePaginatedQuery", () => {
  it("counts a page once, however often Next is pressed while it loads", async () => {
    const list = show();
    expect(await list.shows("a:first")).toEqual({ page: 1, isPaged: true, hasNextPage: true });
    const release = list.hold();
    list.turn(1);
    list.turn(1);
    expect(list.pager()).toEqual({ page: 2, isPaged: true, hasNextPage: false });
    await release();
    expect(await list.shows("a:second")).toEqual({ page: 2, isPaged: true, hasNextPage: true });
    list.turn(1);
    expect(await list.shows("a:third")).toEqual({ page: 3, isPaged: true, hasNextPage: false });
    expect(list.read).toEqual(["first", "second", "third"]);
  });

  it("keeps its pager, and the way forward, while the page before is read again", async () => {
    const list = show();
    await list.shows("a:first");
    list.turn(1);
    await list.shows("a:second");
    list.turn(1);
    await list.shows("a:third");
    list.forget();

    const release = list.hold();
    list.turn(-1);
    list.turn(-1);
    expect(list.items()).toEqual(["a:third"]);
    expect(list.pager()).toEqual({ page: 1, isPaged: true, hasNextPage: true });
    list.turn(1);
    expect(list.pager()).toEqual({ page: 2, isPaged: true, hasNextPage: true });
    await release();
    expect(await list.shows("a:second")).toEqual({ page: 2, isPaged: true, hasNextPage: true });
  });

  it("keeps its pager when a refresh leaves a single page", async () => {
    const list = show();
    await list.shows("a:first");
    list.after.first = null;
    await list.refresh();
    await waitFor(() =>
      expect(list.pager()).toEqual({ page: 1, isPaged: true, hasNextPage: false })
    );
    list.after.first = "second";
    await list.refresh();
    await waitFor(() =>
      expect(list.pager()).toEqual({ page: 1, isPaged: true, hasNextPage: true })
    );
  });

  it("goes back when a refresh leaves the page in view without rows", async () => {
    const list = show();
    await list.shows("a:first");
    list.turn(1);
    await list.shows("a:second");
    list.end("second", "first");
    list.forget();
    const release = list.hold("first");
    await list.refresh();
    // The list is not empty: the page before is on its way.
    await waitFor(() => expect(list.pager().page).toBe(1));
    expect(list.isLoading()).toBe(true);
    await release();
    expect(await list.shows("a:first")).toEqual({ page: 1, isPaged: true, hasNextPage: false });
  });

  it("reads a page that was emptied again when there are rows on it", async () => {
    const list = show();
    await list.shows("a:first");
    list.turn(1);
    await list.shows("a:second");
    list.end("second", "first");
    await list.refresh();
    await list.shows("a:first");
    await list.refresh();
    await waitFor(() => expect(list.pager().hasNextPage).toBe(false));

    list.fill("second", "first");
    await list.refresh();
    await waitFor(() => expect(list.pager().hasNextPage).toBe(true));
    list.turn(1);
    expect(list.pager().page).toBe(2);
    expect((await list.shows("a:second")).page).toBe(2);
  });

  it("does not offer an empty page again until the page before it has been read again", async () => {
    const list = show();
    await list.shows("a:first");
    // The rows of the next page leave the list. The first page, just read, is still fresh.
    list.end("second", "first");
    const release = list.hold("first");
    list.turn(1);
    await waitFor(() => expect(list.pager().page).toBe(1));
    await waitFor(() => expect(list.read).toEqual(["first", "second", "first"]));
    expect(list.items()).toEqual(["a:first"]);
    expect(list.pager()).toEqual({ page: 1, isPaged: true, hasNextPage: false });

    // By the time it answers, exactly as before, there are rows on the next page again.
    list.fill("second", "first");
    await release();
    await waitFor(() => expect(list.pager().hasNextPage).toBe(true));
    list.turn(1);
    expect((await list.shows("a:second")).page).toBe(2);
  });

  it("keeps its pager when a page cannot be read", async () => {
    const list = show();
    await list.shows("a:first");
    list.fail(true);
    list.turn(1);
    await list.failed();
    expect(list.pager()).toEqual({ page: 2, isPaged: true, hasNextPage: false });
    list.forget();
    list.turn(-1);
    await list.failed();
    expect(list.pager()).toEqual({ page: 1, isPaged: true, hasNextPage: true });
  });

  it("believes the page in view about what comes after it, not what it was told before", async () => {
    const list = show();
    await list.shows("a:first");
    list.turn(1);
    await list.shows("a:second");
    // The rows after the first page have been removed meanwhile.
    list.after.first = null;
    list.forget();
    list.turn(-1);
    // The pager stays under the finger that pressed it; it leads nowhere.
    expect(await list.shows("a:first")).toEqual({ page: 1, isPaged: true, hasNextPage: false });
    list.turn(1);
    expect(list.pager().page).toBe(1);
  });

  it("forgets the later pages when the page in view leads to another one", async () => {
    const list = show();
    await list.shows("a:first");
    list.turn(1);
    await list.shows("a:second");
    // The rows of the second page have been removed meanwhile.
    list.after.first = "third";
    list.forget();
    list.turn(-1);
    await list.shows("a:first");
    list.turn(1);
    expect(list.pager()).toEqual({ page: 2, isPaged: true, hasNextPage: false });
    expect(await list.shows("a:third")).toEqual({ page: 2, isPaged: true, hasNextPage: false });
  });

  it("says nothing about the pages of another list until it has been read", async () => {
    const list = show();
    await list.shows("a:first");
    list.after.first = null;
    const release = list.hold();
    list.changeList("b");
    expect(list.items()).toEqual(["a:first"]);
    expect(list.pager()).toEqual({ page: 1, isPaged: false, hasNextPage: false });
    await release();
    expect(await list.shows("b:first")).toEqual({ page: 1, isPaged: false, hasNextPage: false });
  });

  it("starts another list at its first page", async () => {
    const list = show();
    await list.shows("a:first");
    list.turn(1);
    await list.shows("a:second");
    list.after.first = null;
    list.changeList("b");
    expect(await list.shows("b:first")).toEqual({ page: 1, isPaged: false, hasNextPage: false });
    list.changeList("a");
    expect((await list.shows("a:first")).page).toBe(1);
  });
});
