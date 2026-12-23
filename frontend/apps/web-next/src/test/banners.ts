/**
 * The Astryx Banner that holds `element`. A banner's live region (its
 * `role="alert"` or `"status"`) is its title and description alone: its
 * buttons and its details sit beside that region, so a test reaches them
 * through the banner. Astryx's class name for the banner is used only here.
 */
export function bannerOf(element: Element): HTMLElement {
  const banner = element.closest<HTMLElement>(".astryx-banner-frame");
  if (!banner) throw new Error("The element is not in an Astryx Banner");
  return banner;
}
