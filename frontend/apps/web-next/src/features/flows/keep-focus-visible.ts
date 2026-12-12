/**
 * A keyboard or split screen can shrink a scroll area under an already
 * focused field. Reveal it without refocusing or storing the field's value.
 * Also watch the outer viewport when the panel has a minimum height.
 */
export function keepFocusVisible(region: HTMLElement | null, viewport?: HTMLElement) {
  if (!region) return;
  let lastHeight = region.clientHeight;
  const observer = new ResizeObserver((entries) => {
    // When the reader scrolls back during a reply, growing content alone
    // must not pull the focused composer back into view.
    const grew = region.clientHeight > lastHeight;
    lastHeight = region.clientHeight;
    if (grew && viewport && !entries.some(({ target }) => target === viewport)) return;
    const active = document.activeElement;
    if (active && region.contains(active)) {
      active.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
    }
  });
  observer.observe(region);
  if (viewport) observer.observe(viewport);
  return () => observer.disconnect();
}
