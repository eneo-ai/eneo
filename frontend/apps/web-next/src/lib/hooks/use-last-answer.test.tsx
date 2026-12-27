// @vitest-environment jsdom
import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useLastAnswer } from "./use-last-answer";

type View = { list?: string; pages?: number; readAt?: number; stoodIn?: boolean };

/** What a pager knows after each of the pages has been in view, in turn. */
function known(...views: View[]) {
  const queries = views.map(({ list = "a", pages, readAt = 0, stoodIn = false }) => ({
    list,
    data: pages === undefined ? undefined : { pages },
    dataUpdatedAt: readAt,
    isPlaceholderData: stoodIn
  }));
  const { result, rerender } = renderHook(
    ({ list, ...query }: (typeof queries)[number]) => useLastAnswer(list, query)?.pages,
    { initialProps: queries[0]! }
  );
  return queries.map((query) => {
    rerender(query);
    return result.current;
  });
}

describe("useLastAnswer", () => {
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
});
