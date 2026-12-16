import {
  ChatLayoutScrollButton,
  useChatNewMessages,
  useChatStreamScroll
} from "@astryxdesign/core/Chat";
import { useTranslator } from "@astryxdesign/core/i18n";
import {
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject
} from "react";
import { StillLayoutScope } from "@/components/astryx/collapsible";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { cn } from "@/lib/utils";

/**
 * A started conversation: the messages scroll, the composer sits flat under
 * them (decision 16: no glass) and never covers one, so nothing focused can
 * hide behind it (WCAG 2.4.11) at any width.
 *
 * Astryx ChatLayout's wiring, kept: the answer is followed while the reader
 * is at the bottom (`useChatStreamScroll`; its overflow-anchor rule comes
 * nonce'd from the root layout under the CSP), and a button scrolls to the
 * latest, "Nya meddelanden" when an answer grew out of view
 * (`useChatNewMessages` watches the content wrapper, as ChatLayout's context
 * is not exported). It mounts with the scroller: the hooks attach to it once.
 * Disclosures in the messages open and close at once (`StillLayoutScope`), so
 * nothing but the follow hooks moves this scroller while an answer streams.
 *
 * `sheetOver`: a non-modal sheet covers the lower 62 % (decision 28, an
 * answer's activity where the side panel cannot sit beside it). The dock
 * gives up its place (the draft stays), the conversation can scroll its end
 * above the sheet and focus moved in it stops above the sheet (scroll
 * padding); the scroll button under it is inert. Nothing focusable hides
 * behind the sheet (WCAG 2.4.11). What it was opened from (`sheetOpener`)
 * stays in view above it.
 *
 * On a phone a question and the composer would leave no room to read the
 * conversation. They share one scroll with it, in reading order. Both fields
 * stay mounted through a turn or a resize.
 *
 * On a wider screen `overlay` stands over the conversation's end (the
 * assistant's question). The conversation scrolls behind it, so it never
 * shares the dock's scroll with the composer. The scroller pads its end by the
 * overlay's height: the last message can still be read above it, and focus
 * moved in the conversation stops above it (scroll padding, WCAG 2.4.11).
 */
export function ConversationLayout({
  children,
  composer,
  overlay,
  sheetOver = false,
  sheetOpener,
  followKey,
  className
}: {
  /** The message list. */
  children: ReactNode;
  /** The docked composer. */
  composer: ReactNode;
  /** Stands on the composer, over the end of the conversation. */
  overlay?: ReactNode;
  sheetOver?: boolean;
  sheetOpener?: RefObject<HTMLElement | null>;
  /**
   * Changes when the reader sends a question (not when an answer grows): the
   * list then jumps to the end, so the question and its answer are what is on
   * screen even if the reader had scrolled up to an earlier answer.
   */
  followKey?: string;
  className?: string;
}) {
  const t = useTranslator();
  const scrollRef = useRef<HTMLDivElement>(null);
  const { isScrolledUp, isLocked, scrollIfLocked, scrollToBottom, unlock } = useChatStreamScroll({
    scrollRef
  });
  const reading = useRef<{ message: Element; top: number } | "end" | null>(null);
  const column = useRef<HTMLDivElement>(null);
  const hasOverlay = Boolean(overlay) && !sheetOver;
  const phone = usePhoneScreen();
  const inline = phone && hasOverlay;
  const { contentRef, hasNewMessages, dismiss } = useChatNewMessages({
    isLocked,
    onResize: () => {
      if (!restoreReading()) scrollIfLocked();
    }
  });
  const followed = useRef(followKey);
  useLayoutEffect(() => {
    if (followKey === followed.current) return;
    followed.current = followKey;
    reading.current = null;
    dismiss();
    scrollToBottom({ behavior: "instant" });
  }, [followKey, dismiss, scrollToBottom]);
  const overlayRef = useRef<HTMLDivElement>(null);
  const [overlayHeight, setOverlayHeight] = useState(0);
  // At a layout change the scroll passes between the list and the column.
  // Keep the message the reader stopped at, even when its predecessors rewrap.
  const rememberReading = () => {
    const area = inline ? column.current : scrollRef.current;
    const list = scrollRef.current;
    if (!area || !list || !area.clientHeight) return;
    const { left, width, top } = area.getBoundingClientRect();
    // A short question can fit below the last reply even at maximum scroll.
    const atEnd =
      area.scrollHeight - area.scrollTop <= area.clientHeight + 10 ||
      (inline && list.getBoundingClientRect().bottom <= top + 24);
    if (atEnd) {
      // Only the list has Astryx's follow listener. Remember reaching the
      // question in the phone column until the list takes over again.
      reading.current = inline ? "end" : null;
      return;
    }
    const messageAt = (offset: number) =>
      document.elementFromPoint(left + width / 2, top + offset)?.closest(".astryx-chat-message");
    // Look past the gap between turns. During a resize neither point may
    // be on a message, so keep the last known position until layout settles.
    const message = messageAt(8) ?? (area.clientHeight > 36 && messageAt(36));
    if (message && list.contains(message)) {
      reading.current = { message, top: message.getBoundingClientRect().top - top };
    }
  };
  function restoreReading() {
    const anchor = reading.current;
    const area = inline ? column.current : scrollRef.current;
    if (!area || !anchor || anchor === "end" || !area.contains(anchor.message)) return false;
    area.scrollTop +=
      anchor.message.getBoundingClientRect().top - area.getBoundingClientRect().top - anchor.top;
    return true;
  }
  const transferReading = useEffectEvent(() => {
    if (restoreReading()) unlock();
  });
  useLayoutEffect(() => {
    transferReading();
  }, [inline]);
  // When following the latest answer, start at its question, not below
  // it at the end of the separate composer. Leave a reader's focus alone.
  const revealQuestion = useEffectEvent((question: HTMLElement) => {
    const area = column.current;
    if (!area) return;
    if (reading.current !== "end" && (reading.current || isScrolledUp)) return;
    area.scrollTop = question.offsetTop;
    const focused = document.activeElement;
    if (focused && area.contains(focused)) focused.scrollIntoView({ block: "nearest" });
  });
  // A tab can become visible before its parent fits the column. Wait for
  // the measured question and its column to agree with the rendered layout.
  useLayoutEffect(() => {
    const element = overlayRef.current;
    const area = column.current;
    if (!element || !area) return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      const height = area.clientHeight;
      const questionHeight = element.offsetHeight;
      if (!inline && questionHeight !== overlayHeight) {
        setOverlayHeight(questionHeight);
        return;
      }
      if (!questionHeight || (!inline && reading.current !== "end")) return;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (height !== area.clientHeight || questionHeight !== element.offsetHeight) return;
        if (inline) {
          observer.disconnect();
          revealQuestion(element);
        } else if (reading.current === "end") {
          reading.current = null;
          dismiss();
          scrollToBottom({ behavior: "instant" });
        }
      });
    });
    observer.observe(element);
    observer.observe(area);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [hasOverlay, inline, overlayHeight, dismiss, scrollToBottom]);
  // The room the overlay takes from the conversation's end.
  const overlayRoom = hasOverlay && !inline ? overlayHeight : 0;
  const showScrollButton = !inline && !sheetOver && (isScrolledUp || hasNewMessages);
  // Keep the focus ring clear of Astryx's floating button and its bottom
  // gap. Scroll padding guides focus without taking space from the list.
  const scrollPaddingBottom = showScrollButton
    ? `calc(${overlayRoom}px + var(--size-element-md) + var(--spacing-3) + var(--spacing-2))`
    : overlayRoom || undefined;
  useLayoutEffect(() => {
    if (overlayRoom > 0 && reading.current !== "end") scrollIfLocked();
  }, [overlayRoom, scrollIfLocked]);
  // With the end padding in place, before paint.
  useLayoutEffect(() => {
    if (sheetOver) sheetOpener?.current?.scrollIntoView({ block: "nearest" });
  }, [sheetOver, sheetOpener]);

  return (
    <div
      ref={column}
      onScroll={inline ? rememberReading : undefined}
      className={cn("flex min-h-0 flex-col", inline && "relative overflow-y-auto", className)}
    >
      {/* overflow-hidden: the scroll button slides out of view when hidden,
          and must not make the page panel scroll with it. */}
      <div
        className={inline ? "contents" : "relative flex min-h-0 flex-1 flex-col overflow-hidden"}
      >
        <div
          ref={scrollRef}
          onScroll={inline || (isLocked && !hasOverlay) ? undefined : rememberReading}
          // The list pads itself 16 px; the dock's 16 px lines the composer up with it.
          className={cn(
            inline
              ? "shrink-0"
              : "flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-y-contain",
            "transition-none",
            sheetOver ? "scroll-pb-[62dvh] pb-[62dvh]" : "pb-6"
          )}
          // Keep the 24 px of pb-6 under the question. Even a reduced-motion
          // transition can defer the new padding until after Astryx measures it.
          style={{ paddingBottom: overlayRoom ? overlayRoom + 24 : undefined, scrollPaddingBottom }}
        >
          <div ref={contentRef} className="flex flex-1 flex-col">
            <StillLayoutScope>{children}</StillLayoutScope>
          </div>
        </div>
        <div
          hidden={inline}
          inert={sheetOver}
          className="pointer-events-none absolute inset-x-0 bottom-0"
          style={overlayRoom > 0 ? { bottom: overlayRoom } : undefined}
        >
          <ChatLayoutScrollButton
            isVisible={showScrollButton}
            label={hasNewMessages ? t("@astryx.chatLayout.newMessages") : undefined}
            onClick={() => {
              reading.current = null;
              dismiss();
              scrollToBottom();
            }}
          />
        </div>
        {hasOverlay && (
          // On wide screens the question scrolls within the space above the dock.
          <div
            ref={overlayRef}
            className={cn(
              "flex flex-col px-4 pt-2 pb-1",
              inline ? "shrink-0" : "pointer-events-none absolute inset-x-0 bottom-0 max-h-full"
            )}
          >
            <div className="pointer-events-auto mx-auto flex min-h-0 w-full max-w-[680px] flex-col">
              {overlay}
            </div>
          </div>
        )}
      </div>
      <ComposerDock hidden={sheetOver} inline={inline}>
        {composer}
      </ComposerDock>
    </div>
  );
}

/**
 * The composer's place under a conversation, and under the start state on
 * phones and touch screens, where it already stands before the first question
 * (decision 5).
 * When separate, at most two thirds of the height (a phone on its side, a keyboard up, a
 * long draft with attachments): the rest stays the page's, and the dock
 * scrolls what does not fit, its sovereignty note first. pt-1.5 keeps the
 * composer's focus ring (5 px out) inside the clip.
 */
export function ComposerDock({
  children,
  hidden,
  inline
}: {
  children: ReactNode;
  hidden?: boolean;
  inline?: boolean;
}) {
  return (
    <div
      hidden={hidden}
      className={cn(
        "shrink-0 px-4 pt-1.5 pb-3",
        !inline && "max-h-[65%] overflow-y-auto overscroll-y-contain"
      )}
    >
      {children}
    </div>
  );
}
