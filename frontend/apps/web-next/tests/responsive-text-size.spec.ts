import { expect, test } from "./csp";
import { createFixtures, openRoute, walkRoutes } from "./responsive-fixtures";
import { ROUTES } from "./responsive-routes";
import { checkText } from "./responsive-text";

/*
 * What the reader changes about the text, on a 390 px phone, must not cost
 * content. Never baselined: a screen either survives it or does not.
 *
 * - Text at 200% (WCAG 1.4.4; a phone's "larger text", a browser's font size):
 *   no screen may scroll sideways as a whole, and no text may be cut off at the
 *   bottom of its box that was not at 100%. Every rem grows with the text,
 *   buttons and bars included, so a bar that lined up its controls in a row at
 *   100% pushes the page wide at 200% (the phone top bar did, on every
 *   screen). A table or a tab strip scrolling inside its own region is fine.
 * - The text spacing of WCAG 1.4.12 (line height 1.5, paragraph spacing 2,
 *   letter spacing 0.12, word spacing 0.16, all in em): no text may be cut off
 *   that was not cut off without it, and the page must not scroll sideways.
 */

test(
  "screens fit at 200% text and with WCAG 1.4.12 spacing",
  { tag: "@text-size" },
  async ({ browser, baseURL }) => {
    test.setTimeout(15 * 60_000);
    const fixtures = await createFixtures(browser, baseURL, "Text");
    const context = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true };
    const checked: string[] = [];
    let reopened = 0;
    const problems = await walkRoutes(
      browser,
      { baseURL, fixtures, context },
      async (page, pattern, signedIn) => {
        const url = page.url();
        const findings = await checkText(page, pattern, async () => {
          reopened++;
          await openRoute(page, url, signedIn);
        });
        checked.push(pattern);
        return findings;
      }
    );
    console.log(
      `Checked 200% text and WCAG spacing on ${checked.length} routes, reopened ${reopened}.`
    );
    expect(problems, problems.join("\n")).toEqual([]);
    const expected = Object.keys(ROUTES).filter((route) => !("skip" in ROUTES[route]!));
    expect(checked).toEqual(expected);
  }
);
