// @vitest-environment jsdom
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useSearchDraft } from "./use-search-draft";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it("restores a changed URL without letting a pending search overwrite it", () => {
  vi.useFakeTimers();
  const { result, rerender } = renderHook((value: string) => useSearchDraft(value), {
    initialProps: "underlag"
  });
  act(() => result.current.setDraft(" ekonomi "));
  rerender("underlag");
  expect(result.current.draft).toBe(" ekonomi ");
  rerender("protokoll");
  expect(result.current.draft).toBe("protokoll");
  expect(result.current.settled).toBe("protokoll");
  act(() => vi.runAllTimers());
  expect(result.current.settled).toBe("protokoll");
});
