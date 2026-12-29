// @vitest-environment jsdom
import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const scroll = vi.hoisted(() => ({
  scrollToBottom: vi.fn(),
  dismiss: vi.fn(),
  isLocked: false
}));
const keyboard = vi.hoisted(() => ({ lift: 0 }));
vi.mock("@astryxdesign/core/Chat", async () => ({
  KeyboardSurfaceContext: (await import("react")).createContext(false),
  useChatKeyboard: () => ({
    lift: keyboard.lift,
    dockRef: () => {},
    messagesRef: () => {},
    composerRef: { current: null }
  }),
  ChatLayoutScrollButton: () => null,
  useChatStreamScroll: () => ({
    isScrolledUp: true,
    isLocked: scroll.isLocked,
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

import { ConversationLayout, StartLayout } from "./conversation-layout";

beforeEach(() => {
  vi.clearAllMocks();
  keyboard.lift = 0;
  scroll.isLocked = false;
});
afterEach(() => vi.unstubAllGlobals());

const layout = (followKey: string, children = "meddelanden") => (
  <ConversationLayout composer={<div />} followKey={followKey}>
    {children}
  </ConversationLayout>
);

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

it("ends at the top of a keyboard that covers the page, in the conversation and before it", () => {
  keyboard.lift = 336;
  const conversation = render(layout("1:"));
  expect((conversation.container.firstElementChild as HTMLElement).style.paddingBottom).toBe(
    "336px"
  );
  const start = render(<StartLayout composer={<div />}>Hej</StartLayout>);
  expect((start.container.firstElementChild as HTMLElement).style.paddingBottom).toBe("336px");
});

it("keeps the end in view when the keyboard takes room, only for a reader who is there", () => {
  let resized = () => {};
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: () => void) {
        resized = callback;
      }
      observe() {}
      disconnect() {}
    }
  );
  const ui = (sheetOver: boolean) => (
    <ConversationLayout composer={<div />} sheetOver={sheetOver}>
      meddelanden
    </ConversationLayout>
  );
  const view = render(ui(false));
  const scroller = view.container.querySelector(".overflow-y-auto")!;
  const resizeTo = (height: number) => {
    Object.defineProperty(scroller, "clientHeight", { configurable: true, value: height });
    act(() => resized());
  };

  // Scrolled up to an earlier answer: the place is kept.
  resizeTo(560);
  expect(scroll.scrollToBottom).not.toHaveBeenCalled();

  scroll.isLocked = true;
  view.rerender(ui(false));
  resizeTo(260);
  expect(scroll.scrollToBottom).toHaveBeenCalledExactlyOnceWith({ behavior: "instant" });

  // Only the width changed.
  resizeTo(260);
  expect(scroll.scrollToBottom).toHaveBeenCalledTimes(1);

  // Under a sheet the reader's place is what they opened it from.
  view.rerender(ui(true));
  resizeTo(560);
  expect(scroll.scrollToBottom).toHaveBeenCalledTimes(1);
});

it("keeps the start state's dock in the page, hidden, where the composer is centred", () => {
  const view = render(<StartLayout composer={false}>Hej</StartLayout>);
  const dock = view.container.firstElementChild!.lastElementChild as HTMLElement;
  expect(dock.hidden).toBe(true);
  view.rerender(<StartLayout composer={<div />}>Hej</StartLayout>);
  expect(dock.hidden).toBe(false);
});
