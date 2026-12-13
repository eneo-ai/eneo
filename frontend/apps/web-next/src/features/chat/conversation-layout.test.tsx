// @vitest-environment jsdom
import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, onTestFinished, vi } from "vitest";
import { reportResize, setViewport } from "@/test/setup-dom";

const scroll = vi.hoisted(() => ({
  scrollToBottom: vi.fn(),
  dismiss: vi.fn()
}));
vi.mock("@astryxdesign/core/Chat", () => ({
  ChatLayoutScrollButton: () => null,
  useChatStreamScroll: () => ({
    isScrolledUp: true,
    isLocked: false,
    unlock: vi.fn(),
    scrollIfLocked: () => {},
    scrollToBottom: scroll.scrollToBottom
  }),
  useChatNewMessages: () => ({
    contentRef: { current: null },
    hasNewMessages: true,
    dismiss: scroll.dismiss
  })
}));
vi.mock("@astryxdesign/core/i18n", () => ({ useTranslator: () => (key: string) => key }));

import { ConversationLayout } from "./conversation-layout";

beforeEach(() => vi.clearAllMocks());

const layout = (followKey: string, children = "meddelanden") => (
  <ConversationLayout composer={<div />} followKey={followKey}>
    {children}
  </ConversationLayout>
);

it("keeps the scroll button clear of focus without adding height or overriding a sheet", () => {
  const view = render(layout("1:"));
  const list = view.getByText("meddelanden").closest<HTMLElement>(".overflow-y-auto")!;
  expect(list.style.scrollPaddingBottom).toContain("var(--size-element-md)");
  expect(list.style.paddingBottom).toBe("");

  view.rerender(
    <ConversationLayout composer={<div />} sheetOver>
      meddelanden
    </ConversationLayout>
  );
  expect(list.style.scrollPaddingBottom).toBe("");
  expect(list.classList.contains("scroll-pb-[62dvh]")).toBe(true);
});

it("jumps to the end when a question is sent, not when an answer grows, and not on first paint", () => {
  const view = render(layout("1:"));
  expect(scroll.scrollToBottom).not.toHaveBeenCalled();

  // An answer growing under a reader who scrolled up must not pull them down.
  view.rerender(layout("1:", "ett längre svar"));
  expect(scroll.scrollToBottom).not.toHaveBeenCalled();

  // A new question: the list shows it and its answer, whatever was scrolled to.
  view.rerender(layout("2:"));
  expect(scroll.scrollToBottom).toHaveBeenCalledTimes(1);
  expect(scroll.scrollToBottom).toHaveBeenCalledWith({ behavior: "instant" });
  expect(scroll.dismiss).toHaveBeenCalledTimes(1);

  // The question's own pending state: once.
  view.rerender(layout("2:pending"));
  expect(scroll.scrollToBottom).toHaveBeenCalledTimes(2);
});

it.each([
  { question: "long", scrollHeight: 2500, scrollTop: 1800 },
  { question: "short", scrollHeight: 2000, scrollTop: 1600 }
])("follows a $question question after resize", async ({ scrollHeight, scrollTop }) => {
  const view = render(
    <ConversationLayout composer={<div />} overlay={<div>Fråga</div>}>
      <div className="astryx-chat-message">Tidigare svar</div>
    </ConversationLayout>
  );
  const message = view.getByText("Tidigare svar");
  const list = message.closest<HTMLElement>(".overflow-y-auto")!;
  Object.defineProperties(list, { clientHeight: { value: 400 }, scrollHeight: { value: 1600 } });
  const hitTest = Object.getOwnPropertyDescriptor(document, "elementFromPoint");
  Object.defineProperty(document, "elementFromPoint", {
    configurable: true,
    value: (_x: number, y: number) => (y < 24 ? list : message)
  });
  onTestFinished(() => {
    if (hitTest) Object.defineProperty(document, "elementFromPoint", hitTest);
    else Reflect.deleteProperty(document, "elementFromPoint");
  });

  // The reader stops just above an answer, in the gap between turns.
  // Earlier messages rewrap on a phone.
  list.scrollTop = 500;
  message.getBoundingClientRect = () => {
    const area = message.closest<HTMLElement>(".overflow-y-auto")!;
    const start = area === list ? 524 : 900;
    return new DOMRect(0, start - area.scrollTop, 320, 100);
  };
  fireEvent.scroll(list);
  act(() => setViewport("phone"));

  const column = message.closest<HTMLElement>(".overflow-y-auto")!;
  expect(column).not.toBe(list);
  expect(message.getBoundingClientRect().top).toBe(24);
  expect(scroll.scrollToBottom).not.toHaveBeenCalled();

  // A long question can reach the top. With a short one the column stops
  // at its bottom with the last reply still visible at the top.
  Object.defineProperties(column, {
    clientHeight: { value: 400 },
    scrollHeight: { value: scrollHeight }
  });
  list.getBoundingClientRect = () => new DOMRect(0, -column.scrollTop, 320, 1800);
  message.getBoundingClientRect = () => new DOMRect(0, 900 - column.scrollTop, 320, 876);
  column.scrollTop = scrollTop;
  fireEvent.scroll(column);
  act(() => setViewport("desktop"));
  const overlay = view.getByText("Fråga").parentElement!.parentElement!;
  let height = 36;
  Object.defineProperty(overlay, "offsetHeight", { get: () => height });
  act(() => reportResize(column, { height: 400 }));
  height = 285;
  await act(() => new Promise<void>((done) => requestAnimationFrame(() => done())));
  expect(scroll.scrollToBottom).not.toHaveBeenCalled();
  act(() => reportResize(column, { height: 600 }));
  // The observer sees the new measurement after the padding is applied.
  act(() => reportResize(column, { height: 600 }));
  await waitFor(() =>
    expect(scroll.scrollToBottom).toHaveBeenCalledExactlyOnceWith({ behavior: "instant" })
  );
});
