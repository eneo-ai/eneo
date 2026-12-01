import { useEffect, useRef, useState } from "react";

/**
 * The section a sectioned editor's links mark current, from where every
 * section is now. Not from what changed since the last look: that answer would
 * depend on the direction and the route of the scroll.
 *
 * `line` is where a section's link puts the section's top: under the sticky
 * header, by the anchors' scroll margin. The current section is the last one
 * whose top has reached that line. So a section a link has just brought there
 * is current, not the one that ends just above it, and while the page scrolls
 * by hand it is the one whose heading sits at the header. Before any section
 * has reached the line, the first is current.
 *
 * The last sections may never reach the line: the page ends first. At the
 * page's end, `picked` (the section whose link was used) stays current when it
 * is the one that reached the line or one below it, so a link near the bottom
 * marks what it was used for.
 */
export function sectionInView(
  sections: readonly { id: string; top: number }[],
  line: number,
  isAtEnd: boolean,
  picked: string | null
): string | undefined {
  // A pixel of slack: a scroll lands on a device pixel, not on the CSS one.
  const reached = Math.max(
    0,
    sections.findLastIndex((section) => section.top <= line + 1)
  );
  if (
    picked !== null &&
    isAtEnd &&
    sections.slice(reached).some((section) => section.id === picked)
  ) {
    return picked;
  }
  return sections[reached]?.id;
}

/**
 * The section to mark current among the sections with these ids, and `pick`,
 * for a section's link to call when it is used. The page is read once a frame
 * while it scrolls or resizes, so the mark follows the section at the header.
 *
 * The section the address's fragment names counts as picked too: on arrival
 * (a reload, a shared link) and when Back or Forward changes the fragment.
 * The section links are plain anchors, so the browser fires `hashchange` for
 * both a link and a move in history. A fragment that names no section (Back
 * to the address without one, a skip link) leaves nothing picked.
 *
 * A picked section stays marked until the person moves the page themselves
 * (a wheel, a touch, a key, a press such as on the scrollbar) and that puts
 * another section at the header. A scroll the page makes on its own does not
 * drop it: the jump to a linked section can land in steps, and the header's
 * measured height can move the sections once it has landed.
 */
export function useSectionInView(ids: readonly string[]) {
  const [arrival] = useState(() => linkedSection(ids));
  const [current, setCurrent] = useState(arrival ?? ids[0] ?? "");
  const picked = useRef(arrival);
  // Set by the person's own input, cleared by each pick: the press or key
  // that uses a link comes just before the pick and is not a scroll by hand.
  // It stays set after a look, as momentum keeps scrolling after a touch ends.
  const movedByHand = useRef(false);
  const key = ids.join("\n");

  useEffect(() => {
    const sectionIds = key.split("\n");
    const first = document.getElementById(sectionIds[0] ?? "");
    if (!first) return;
    const page = document.scrollingElement ?? document.documentElement;
    const root = scrollRoot(first) ?? page;
    let frame = 0;

    const update = () => {
      frame = 0;
      // A section CSS hides (a phone shows one at a time) has no place on the page.
      const shown = sectionIds
        .map((id) => document.getElementById(id))
        .filter(
          (element): element is HTMLElement =>
            element !== null && element.getClientRects().length > 0
        );
      const firstShown = shown[0];
      if (!firstShown) return;
      // Where an anchor lands: the scroll box's top, its scroll padding, and the
      // sections' scroll margin, which holds the header's measured height.
      const line =
        (root === page ? 0 : root.getBoundingClientRect().top + root.clientTop) +
        pixels(getComputedStyle(root).scrollPaddingTop) +
        pixels(getComputedStyle(firstShown).scrollMarginTop);
      const isAtEnd = root.scrollTop + root.clientHeight >= root.scrollHeight - 2;
      // Only a section on the page can stay marked as picked.
      const live = shown.some((element) => element.id === picked.current) ? picked.current : null;
      const inView = sectionInView(
        shown.map((element) => ({ id: element.id, top: element.getBoundingClientRect().top })),
        line,
        isAtEnd,
        live
      );
      let next = inView;
      if (live !== null) {
        if (movedByHand.current && inView !== live) picked.current = null;
        else next = live;
      }
      if (next !== undefined) setCurrent(next);
    };
    const schedule = () => {
      if (frame === 0) frame = requestAnimationFrame(update);
    };
    const onInput = () => {
      movedByHand.current = true;
    };
    const onHashChange = () => {
      picked.current = linkedSection(sectionIds);
      movedByHand.current = false;
      schedule();
    };

    const target = root === page ? window : root;
    target.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    window.addEventListener("hashchange", onHashChange);
    // Capture: the flag is set before a key or press handler below picks.
    for (const type of BY_HAND) {
      window.addEventListener(type, onInput, { capture: true, passive: true });
    }
    schedule();
    return () => {
      target.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      window.removeEventListener("hashchange", onHashChange);
      for (const type of BY_HAND) window.removeEventListener(type, onInput, { capture: true });
      cancelAnimationFrame(frame);
    };
  }, [key]);

  const pick = (id: string) => {
    picked.current = id;
    movedByHand.current = false;
    setCurrent(id);
  };
  return [current, pick] as const;
}

/** Input with which the person moves the page (the scrollbar takes a press). */
const BY_HAND = ["wheel", "touchmove", "keydown", "pointerdown"] as const;

/** The section the address's fragment names, when it is one of these. */
function linkedSection(ids: readonly string[]): string | null {
  const id = window.location.hash.slice(1);
  return ids.includes(id) ? id : null;
}

/** The nearest ancestor that scrolls (the app's page panel), if any. */
function scrollRoot(element: Element) {
  for (let node = element.parentElement; node; node = node.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(node).overflowY)) return node;
  }
  return null;
}

const pixels = (value: string) => Number.parseFloat(value) || 0;
