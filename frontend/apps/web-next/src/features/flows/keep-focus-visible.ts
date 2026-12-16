/**
 * A keyboard or split screen can shrink a scroll area under an already
 * focused field. Reveal it without refocusing or storing the field's value.
 * Also watch the outer viewport when the panel has a minimum height.
 */
export function keepFocusVisible(region: HTMLElement | null, viewport?: HTMLElement) {
  if (!region) return;
  // The section can move when a notice appears. Measure from the start
  // of the scrolling content so later manual scrolls still take effect.
  const measure = () => ({
    section: region.clientHeight,
    viewport: viewport?.clientHeight ?? Infinity,
    offset: viewport
      ? region.getBoundingClientRect().top +
        region.clientTop -
        viewport.getBoundingClientRect().top -
        viewport.clientTop +
        viewport.scrollTop
      : 0
  });
  let size = measure();
  const observer = new ResizeObserver((entries) => {
    // When the reader scrolls back during a reply, growing content alone
    // must not pull the focused composer back into view.
    const previous = size;
    size = measure();
    const grew =
      Math.min(size.section, size.viewport) > Math.min(previous.section, previous.viewport);
    if (grew && viewport && !entries.some(({ target }) => target === viewport)) return;
    const active = document.activeElement;
    if (active && region.contains(active)) {
      // A reader may have scrolled an inline composer out of sight on purpose.
      // Only a field within the old or the new bounds needs rescue on resize.
      if (viewport) {
        const field = active.getBoundingClientRect();
        const top = region.getBoundingClientRect().top + region.clientTop;
        const visible = (bounds: typeof size) => {
          const start = viewport.scrollTop - bounds.offset;
          return (
            field.bottom - top >= Math.max(0, start) &&
            field.top - top <= Math.min(bounds.section, start + bounds.viewport)
          );
        };
        if (!visible(previous) && !visible(size)) return;
      }
      active.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
    }
  });
  observer.observe(region);
  if (viewport) observer.observe(viewport);
  return () => observer.disconnect();
}
