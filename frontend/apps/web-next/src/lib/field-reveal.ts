/*
 * Focus not obscured (ACCESSIBILITY.md rule 3, WCAG 2.4.11). On a touch screen Astryx
 * reveals a focused text field itself, to keep it above the on-screen keyboard, in place of
 * the browser. It measures against the scroller's box and not its scroll padding, so a field
 * that takes focus from further down the page (Tab on an attached keyboard, the on-screen
 * keyboard's previous button) lands under the sticky page bar, and one from further up
 * under a phone's docked actions. This moves such a field back inside the padding.
 */

/** An element's edges in viewport coordinates, as getBoundingClientRect() gives them. */
type Edges = Pick<DOMRectReadOnly, "top" | "bottom">;

/**
 * Whether `field` lies partly in the padding of `port`, its scroller's box. A field taller
 * than the room between the bars stays where it is.
 */
export function isInScrollPadding(
  field: Edges,
  port: Edges,
  padding: { top: number; bottom: number }
): boolean {
  const top = port.top + padding.top;
  const bottom = port.bottom - padding.bottom;
  if (field.bottom - field.top > bottom - top) return false;
  return field.top < top || field.bottom > bottom;
}

/**
 * The scroller whose padding the page's bars reserve for `element`: its nearest scrolling
 * ancestor. None for a field that scrolling the page cannot move: one in a dialog or popover
 * (the top layer), or in a bar that is itself fixed or stuck to an edge.
 */
function scrollerOf(element: Element): HTMLElement | null {
  for (let node = element.parentElement; node; node = node.parentElement) {
    const { overflowY, position, top, bottom } = getComputedStyle(node);
    if ((overflowY === "auto" || overflowY === "scroll") && node.scrollHeight > node.clientHeight) {
      return node;
    }
    // Stuck up or down the page; a column pinned sideways still scrolls with it.
    const isStuck =
      position === "sticky" && [top, bottom].some((inset) => inset !== "auto" && inset !== "");
    if (position === "fixed" || isStuck || node.matches("dialog, [popover]")) return null;
  }
  return null;
}

function onFocusIn(event: FocusEvent) {
  const field = event.target;
  if (!(field instanceof HTMLElement) || !field.matches("input, textarea")) return;
  if (!matchMedia("(pointer: coarse)").matches) return;
  const scroller = scrollerOf(field);
  if (!scroller) return;
  const style = getComputedStyle(scroller);
  const padding = {
    top: parseFloat(style.scrollPaddingTop) || 0,
    bottom: parseFloat(style.scrollPaddingBottom) || 0
  };
  if (isInScrollPadding(field.getBoundingClientRect(), scroller.getBoundingClientRect(), padding)) {
    // The browser's own scroll honours the padding.
    field.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
}

/**
 * Keeps focused text fields clear of the page's bars until the returned call. Astryx scrolls
 * in the field's own focus listeners, which run before this one on the document.
 */
export function keepFieldsClearOfBars(): () => void {
  document.addEventListener("focusin", onFocusIn);
  return () => document.removeEventListener("focusin", onFocusIn);
}
