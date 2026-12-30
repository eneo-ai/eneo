import { isDeepStrictEqual } from "node:util";
import type { Page } from "@playwright/test";
import { test } from "./csp";
import { applyTextSpacing, measure, type PageMeasure } from "./responsive-measure";

async function baseline(page: Page) {
  const state = await page.evaluate(() => {
    const root = document.documentElement;
    return {
      url: location.href,
      value: root.style.getPropertyValue("font-size"),
      priority: root.style.getPropertyPriority("font-size"),
      font: getComputedStyle(root).fontSize,
      width: root.scrollWidth,
      height: root.scrollHeight,
      text: document.body.innerText,
      sheets: document.adoptedStyleSheets.length
    };
  });
  return { state, layout: await measure(page, { vertical: true }) };
}

function clipped(layout: PageMeasure, verticalOnly = false) {
  return new Set(
    layout.violations
      .filter((v) => v.kind === "clippedY" || (!verticalOnly && v.kind === "clipped"))
      .map((v) => v.key)
  );
}

/** Check both settings independently on a single visit whenever the layout recovers. */
export async function checkText(page: Page, pattern: string, reopen: () => Promise<void>) {
  const before = await baseline(page);
  const problems: string[] = [];
  await test.step(`200% text on ${pattern}`, async () => {
    await page.evaluate(() =>
      document.documentElement.style.setProperty("font-size", "200%", "important")
    );
    await page.waitForTimeout(400);
    const after = await measure(page, { vertical: true });
    if (after.overflowDoc > 0) {
      problems.push(`${pattern}: the page scrolls sideways by ${after.overflowDoc} px at 200%`);
    }
    const was = clipped(before.layout, true);
    for (const key of clipped(after, true)) {
      if (!was.has(key)) problems.push(`${pattern}: text cut off at the bottom at 200%: ${key}`);
    }
  });

  await test.step(`WCAG 1.4.12 spacing on ${pattern}`, async () => {
    // Restore the original inline declaration, including !important. A responsive
    // component may retain state after reflow, so verify the reset before reuse.
    await page.evaluate(async ({ value, priority }) => {
      const root = document.documentElement;
      if (value) root.style.setProperty("font-size", value, priority);
      else root.style.removeProperty("font-size");
      await document.fonts.ready;
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }, before.state);
    let restored = await baseline(page);
    if (!isDeepStrictEqual(restored, before)) {
      await reopen();
      restored = await baseline(page);
    }
    await applyTextSpacing(page);
    await page.waitForTimeout(400);
    const after = await measure(page, { vertical: true });
    if (after.overflowDoc > restored.layout.overflowDoc) {
      problems.push(
        `${pattern}: the page scrolls sideways by ${after.overflowDoc} px with WCAG spacing`
      );
    }
    const was = clipped(restored.layout);
    for (const key of clipped(after)) {
      if (!was.has(key)) problems.push(`${pattern}: text cut off with WCAG spacing: ${key}`);
    }
  });
  return problems;
}
