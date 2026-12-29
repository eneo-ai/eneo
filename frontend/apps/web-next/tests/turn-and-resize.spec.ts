import type { Page } from "@playwright/test";
import { expect, test } from "./csp";
import { STORAGE_STATE } from "../playwright.config";
import { createFixtures, openRoute } from "./responsive-fixtures";
import { ROUTES, type Fixtures } from "./responsive-routes";

/*
 * The turn-and-resize contract: a phone turned, an iPad split or a window dragged
 * crosses 768 px with something open, and nothing may be lost or swapped. Every
 * dialog that a screen's create-style buttons open is opened on a phone, a field in
 * it is filled and focused, and the viewport crosses 768 px and comes back. The dialog
 * is still open, the field is the very same element (a remount drops the mark set
 * on it), holds what was typed and keeps focus. This is the biggest class of real
 * bug found in the responsive pass: a layout that swaps a component at a breakpoint
 * rebuilds it, and a recording or a half-typed form is gone.
 *
 * CONTRACT_ROUTES=<regexp> narrows the routes and their required dialogs together.
 */

const PHONE = { width: 390, height: 844 };
const CROSSINGS = [
  { name: "an iPad portrait", width: 820, height: 1180 },
  { name: "a desktop", width: 1280, height: 800 }
];
const OPENERS = /^(skapa|ny|nytt|ny |lägg till|bjud in|importera|create|new|add|invite|import)\b/i;
const MARK = "data-turn-mark";

let fixtures: Fixtures;
test.beforeAll(async ({ browser, baseURL }) => {
  fixtures = await createFixtures(browser, baseURL, "Turn");
});

/** The names of the buttons on the screen that are likely to open a form dialog. */
async function openerNames(page: Page): Promise<string[]> {
  const names = await page
    .getByRole("main")
    .getByRole("button")
    .evaluateAll((buttons) =>
      buttons.map((button) =>
        (button.getAttribute("aria-label") ?? button.textContent ?? "").trim()
      )
    );
  return [...new Set(names.filter((name) => OPENERS.test(name)))].slice(0, 3);
}

test(
  "a dialog's field survives crossing 768 px and back",
  { tag: "@turn" },
  async ({ browser, baseURL }) => {
    test.setTimeout(15 * 60_000);
    const context = await browser.newContext({
      baseURL,
      storageState: STORAGE_STATE,
      viewport: PHONE,
      hasTouch: true,
      isMobile: true
    });
    const page = await context.newPage();
    const problems: string[] = [];
    const covered: string[] = [];
    const filter = process.env.CONTRACT_ROUTES && new RegExp(process.env.CONTRACT_ROUTES);

    for (const [pattern, entry] of Object.entries(ROUTES)) {
      if ("skip" in entry || entry.auth === "out") continue;
      if (filter && !filter.test(pattern)) continue;
      const required = entry.dialogs ?? [];
      try {
        await openRoute(page, entry.url(fixtures), true);
      } catch (error) {
        if (required.length)
          throw new Error(`${pattern}: could not check ${required.join(", ")}`, { cause: error });
        continue; // the contract reports a screen that does not open
      }
      // Discovery can find new forms. Its name pattern and three-button limit
      // must never decide whether a known form is exercised.
      const names = new Set([...required, ...(await openerNames(page))]);
      for (const name of names) {
        const where = `${pattern} › ${name}`;
        const mandatory = required.includes(name);
        await page.setViewportSize(PHONE);
        await openRoute(page, entry.url(fixtures), true);
        const opener = page.getByRole("main").getByRole("button", { name, exact: true }).first();
        if (mandatory) await expect(opener, where).toBeVisible();
        else if (!(await opener.isVisible())) continue;
        await opener.click();
        const dialog = page.getByRole("dialog").last();
        if (mandatory) await expect(dialog, where).toBeVisible();
        else if (!(await dialog.isVisible())) continue;
        const field = dialog
          .locator("input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea")
          .first();
        if (mandatory) await expect(field, where).toBeEditable();
        else if (!(await field.isVisible())) {
          await page.keyboard.press("Escape");
          continue;
        }
        await field.evaluate((element, mark) => element.setAttribute(mark, "1"), MARK);
        await field.fill("Tur och retur");
        await field.focus();
        for (const size of [...CROSSINGS, { name: "the phone again", ...PHONE }]) {
          await page.setViewportSize({ width: size.width, height: size.height });
          await page.waitForTimeout(300);
          const marked = page.locator(`[${MARK}]`);
          if ((await marked.count()) !== 1) {
            problems.push(`${where}: the field was rebuilt at ${size.name}`);
            break;
          }
          if (!(await dialog.isVisible()))
            problems.push(`${where}: the dialog closed at ${size.name}`);
          if ((await marked.inputValue().catch(() => "")) !== "Tur och retur")
            problems.push(`${where}: what was typed is gone at ${size.name}`);
          if (!(await marked.evaluate((element) => element === document.activeElement)))
            problems.push(`${where}: focus left the field at ${size.name}`);
        }
        covered.push(where);
        await page.keyboard.press("Escape");
      }
    }
    await context.close();
    test.info().annotations.push({ type: "dialogs", description: covered.join("; ") });
    console.log(`turn-and-resize covered ${covered.length} dialogs: ${covered.join("; ")}`);
    expect(problems, problems.join("\n")).toEqual([]);
    expect(covered, "No editable dialog was exercised on the selected routes").not.toHaveLength(0);
  }
);
