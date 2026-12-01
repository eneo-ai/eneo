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
 * A picked section stays marked until the page puts another one there.
 */
export function useSectionInView(ids: readonly string[]) {
  const [current, setCurrent] = useState(ids[0] ?? "");
  const picked = useRef<string | null>(null);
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
      const next = sectionInView(
        shown.map((element) => ({ id: element.id, top: element.getBoundingClientRect().top })),
        line,
        isAtEnd,
        picked.current
      );
      if (next !== picked.current) picked.current = null;
      if (next !== undefined) setCurrent(next);
    };
    const schedule = () => {
      if (frame === 0) frame = requestAnimationFrame(update);
    };

    const target = root === page ? window : root;
    target.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    schedule();
    return () => {
      target.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      cancelAnimationFrame(frame);
    };
  }, [key]);

  const pick = (id: string) => {
    picked.current = id;
    setCurrent(id);
  };
  return [current, pick] as const;
}

/** The nearest ancestor that scrolls (the app's page panel), if any. */
function scrollRoot(element: Element) {
  for (let node = element.parentElement; node; node = node.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(node).overflowY)) return node;
  }
  return null;
}

const pixels = (value: string) => Number.parseFloat(value) || 0;
