import {
  ChatLayoutScrollButton,
  KeyboardSurfaceContext,
  useChatKeyboard,
  useChatNewMessages,
  useChatStreamScroll
} from "@astryxdesign/core/Chat";
import { useMergedRefs } from "@astryxdesign/core/hooks";
import { useTranslator } from "@astryxdesign/core/i18n";
import {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type Ref,
  type RefObject
} from "react";
import { StillLayoutScope } from "@/components/astryx/collapsible";
import { cn } from "@/lib/utils";
import { ReadingContext } from "./reading-context";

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
 * The composer rests on the software keyboard (`useChatKeyboard`): where the
 * keyboard covers the page (Safari before iOS 27.3) the layout ends at the
 * keyboard's top and the page does not pan to the field; where the browser
 * resizes the page instead, the shell's `h-dvh` does the same and the lift is 0.
 *
 * Scrolling up in the conversation makes a phone's composer one row (`ReadingContext`).
 *
 * `sheetOver`: a non-modal sheet covers the lower 62 % (decision 28, an
 * answer's activity where the side panel cannot sit beside it). The dock
 * gives up its place (the draft stays), the conversation can scroll its end
 * above the sheet and focus moved in it stops above the sheet (scroll
 * padding); the scroll button under it is inert. Nothing focusable hides
 * behind the sheet (WCAG 2.4.11). What it was opened from (`sheetOpener`)
 * stays in view above it.
 */
export function ConversationLayout({
  children,
  composer,
  sheetOver = false,
  sheetOpener,
  followKey,
  className
}: {
  /** The message list. */
  children: ReactNode;
  /** The docked composer. */
  composer: ReactNode;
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
  const rootRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const { isScrolledUp, isLocked, scrollIfLocked, scrollToBottom } = useChatStreamScroll({
    scrollRef
  });
  const { contentRef, hasNewMessages, dismiss } = useChatNewMessages({
    isLocked,
    onResize: scrollIfLocked
  });
  const { lift, dockRef, messagesRef, composerRef } = useChatKeyboard({
    rootRef,
    scrollRef,
    isSelfScrolling: true,
    scrollToBottom
  });
  // The room for the messages changes under a reader at the end: the browser
  // resizes the page for the keyboard, or a draft grows. The hooks above follow
  // the content's size only. Under a sheet the reader's place is the opener's.
  const keepEnd = useEffectEvent(() => {
    if (isLocked && !sheetOver) scrollToBottom({ behavior: "instant" });
  });
  useEffect(() => {
    const scroller = scrollRef.current;
    if (!scroller) return;
    let height = scroller.clientHeight;
    const observer = new ResizeObserver(() => {
      if (scroller.clientHeight === height) return;
      height = scroller.clientHeight;
      keepEnd();
    });
    observer.observe(scroller);
    return () => observer.disconnect();
  }, []);
  const [isReading, setIsReading] = useState(false);
  const reading = useMemo(
    () => ({ isReading, stopReading: () => setIsReading(false) }),
    [isReading]
  );
  const dock = useRef<HTMLDivElement>(null);
  const mergedDockRef = useMergedRefs(dock, dockRef);
  const onScrollUp = useEffectEvent((fromEnd: number) => {
    // While the end is followed, messages that load or resize move the list too.
    if (isLocked) return;
    // Further from the end than the dock is tall: the room it gives up then never
    // reaches past the end, which would move what is being read.
    if (fromEnd > (dock.current?.offsetHeight ?? 0)) setIsReading(true);
  });
  useEffect(() => {
    const scroller = scrollRef.current;
    if (!scroller) return;
    let last = scroller.scrollTop;
    const onScroll = () => {
      const { scrollTop, scrollHeight, clientHeight } = scroller;
      const wentUp = scrollTop < last;
      last = scrollTop;
      if (wentUp) onScrollUp(scrollHeight - scrollTop - clientHeight);
    };
    scroller.addEventListener("scroll", onScroll, { passive: true });
    return () => scroller.removeEventListener("scroll", onScroll);
  }, []);
  const followed = useRef(followKey);
  useLayoutEffect(() => {
    if (followKey === followed.current) return;
    followed.current = followKey;
    setIsReading(false);
    dismiss();
    scrollToBottom({ behavior: "instant" });
  }, [followKey, dismiss, scrollToBottom]);
  // With the end padding in place, before paint.
  useLayoutEffect(() => {
    if (sheetOver) sheetOpener?.current?.scrollIntoView({ block: "nearest" });
  }, [sheetOver, sheetOpener]);

  return (
    <div
      ref={rootRef}
      className={cn("flex min-h-0 flex-col", className)}
      style={{ paddingBottom: lift }}
    >
      {/* overflow-hidden: the scroll button slides out of view when hidden,
          and must not make the page panel scroll with it. */}
      <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
        <div
          ref={scrollRef}
          // The list pads itself 16 px; the dock's 16 px lines the composer up with it.
          className={cn(
            "flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-y-contain",
            sheetOver ? "scroll-pb-[62dvh] pb-[62dvh]" : "pb-6"
          )}
        >
          <div ref={contentRef} className="flex flex-1 flex-col">
            <div ref={messagesRef} className="flex flex-1 flex-col">
              <StillLayoutScope>{children}</StillLayoutScope>
            </div>
          </div>
        </div>
        <div inert={sheetOver} className="pointer-events-none absolute inset-x-0 bottom-0">
          <ChatLayoutScrollButton
            isVisible={isScrolledUp || hasNewMessages}
            label={hasNewMessages ? t("@astryx.chatLayout.newMessages") : undefined}
            onClick={() => {
              dismiss();
              scrollToBottom();
            }}
          />
        </div>
      </div>
      <ComposerDock hidden={sheetOver} dockRef={mergedDockRef} composerRef={composerRef}>
        <ReadingContext value={reading}>{composer}</ReadingContext>
      </ComposerDock>
    </div>
  );
}

const stayPut = () => {};

/**
 * The start state: what greets the reader scrolls, and on a phone or a touch
 * screen the composer is docked under it where it stays once the conversation
 * starts (decision 5), on the software keyboard as there. The dock is in the
 * page without a composer too, since the keyboard's listeners attach to it once.
 */
export function StartLayout({
  children,
  composer
}: {
  children: ReactNode;
  /** The docked composer; none where it is centred in the page. */
  composer: ReactNode;
}) {
  const rootRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const { lift, dockRef, composerRef } = useChatKeyboard({
    rootRef,
    scrollRef,
    isSelfScrolling: true,
    scrollToBottom: stayPut
  });
  return (
    <div ref={rootRef} className="flex min-h-0 flex-1 flex-col" style={{ paddingBottom: lift }}>
      <div
        ref={scrollRef}
        className="flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-y-contain"
      >
        {children}
      </div>
      <ComposerDock hidden={!composer} dockRef={dockRef} composerRef={composerRef}>
        {composer}
      </ComposerDock>
    </div>
  );
}

/**
 * The composer's place under a conversation, and under the start state on
 * phones and touch screens, where it already stands before the first question
 * (decision 5).
 * At most two thirds of the height (a phone on its side, a keyboard up, a
 * long draft with attachments): the rest stays the page's, and the dock
 * scrolls what does not fit, its reminder to check sources first. pt-1.5 keeps the
 * composer's focus ring (5 px out) inside the clip.
 */
function ComposerDock({
  children,
  hidden,
  dockRef,
  composerRef
}: {
  children: ReactNode;
  hidden?: boolean;
  dockRef: Ref<HTMLDivElement>;
  composerRef: Ref<HTMLDivElement>;
}) {
  return (
    <div
      ref={dockRef}
      hidden={hidden}
      className="max-h-[65%] shrink-0 overflow-y-auto overscroll-y-contain"
    >
      {/* The keyboard's Done leaves the focus here, so the next tap or Tab starts
          from the composer. */}
      <KeyboardSurfaceContext value={true}>
        <div
          ref={composerRef}
          className="focus-visible:outline-ring px-4 pt-1.5 pb-3 focus-visible:outline-2 focus-visible:-outline-offset-2"
        >
          {children}
        </div>
      </KeyboardSurfaceContext>
    </div>
  );
}
