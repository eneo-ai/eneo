/**
 * A keyboard or split screen can shrink a scroll area under an already
 * focused field. Reveal it without refocusing or storing the field's value.
 * Also watch the outer viewport when the panel has a minimum height.
 */
export function keepFocusVisible(region: HTMLElement | null, viewport?: HTMLElement) {
  if (!region) return;
  // During a layout change the chat can briefly measure the full history.
  const visibleHeight = () =>
    viewport ? Math.min(region.clientHeight, viewport.clientHeight) : region.clientHeight;
  let lastHeight = visibleHeight();
  const observer = new ResizeObserver((entries) => {
    // When the reader scrolls back during a reply, growing content alone
    // must not pull the focused composer back into view.
    const previousHeight = lastHeight;
    lastHeight = visibleHeight();
    const grew = lastHeight > previousHeight;
    if (grew && viewport && !entries.some(({ target }) => target === viewport)) return;
    const active = document.activeElement;
    if (active && region.contains(active)) {
      // A reader may have scrolled an inline composer out of sight on purpose.
      // Only a field within the old or the new bounds needs rescue on resize.
      if (viewport) {
        const field = active.getBoundingClientRect();
        const top = region.getBoundingClientRect().top;
        if (field.bottom < top || field.top - top > Math.max(previousHeight, lastHeight)) return;
      }
      active.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
    }
  });
  observer.observe(region);
  if (viewport) observer.observe(viewport);
  return () => observer.disconnect();
}
