import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "./csp";
import { createSpace, uniqueName } from "./helpers";
import { WCAG_22_AA_TAGS } from "../src/test/wcag";

test.skip(!process.env.E2E_BASE_URL, "Verifies Flows on FastAPI serving the Vite build.");

// This path is authored with the manual editor; the authoring chat is never used.
test(
  "manually creates, publishes and runs a flow, then opens its history",
  { tag: "@vite" },
  async ({ page }) => {
    test.setTimeout(120_000);
    const space = await createSpace(page, uniqueName("E2E manual flow"));
    await page.goto(`${space}/flows`);
    await page
      .getByRole("main")
      .getByRole("button", { name: "Nytt flöde", exact: true })
      .first()
      .click();
    const create = page.getByRole("dialog", { name: "Nytt flöde" });
    const flowName = uniqueName("Manuellt flöde");
    await create.getByLabel(/^Namn/i).fill(flowName);
    await create.getByRole("button", { name: "Skapa flöde", exact: true }).click();
    await expect(page).toHaveURL(/\/flows\/[^/?]+$/);
    const flowUrl = page.url();
    await page.getByRole("button", { name: "Lägg till steg", exact: true }).first().click();
    const add = page.getByRole("dialog", { name: "Lägg till steg", exact: true });
    await add.getByRole("radio", { name: "Sätt ihop text", exact: true }).check();
    await add.getByRole("button", { name: "Lägg till Sätt ihop text", exact: true }).click();
    await expect(add).toBeHidden();
    // The step is named after its kind; the editor renames it.
    await page.getByRole("button", { name: /Redigera.*Sätt ihop text/ }).click();
    const editorName = page.getByRole("textbox", { name: /^Stegnamn/ });
    await expect(editorName).toHaveValue("Sätt ihop text");
    await editorName.fill("Manuellt steg");
    await page
      .getByRole("textbox", { name: /^Egen text till steget/ })
      .fill("Det manuella flödet fungerar.");
    const uploads = page.getByRole("switch", { name: /^Ta emot filer/ });
    await uploads.focus();
    await page.keyboard.press("Space");
    await expect(uploads).toBeChecked();
    const txt = page.getByRole("checkbox", { name: "TXT", exact: true });
    await txt.focus();
    await page.keyboard.press("Space");
    await expect(txt).toBeChecked();
    await txt.scrollIntoViewIfNeeded();
    await page.screenshot({
      path: test.info().outputPath("manual-flow-inputs-desktop.png"),
      fullPage: true
    });

    await page.evaluate(() => history.back());
    const leave = page.getByRole("alertdialog");
    await expect(leave).toBeVisible();
    await leave.getByRole("button", { name: "Fortsätt redigera", exact: true }).click();
    await expect(page.getByRole("textbox", { name: /^Egen text till steget/ })).toHaveValue(
      "Det manuella flödet fungerar."
    );

    await page.setViewportSize({ width: 320, height: 844 });
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      .toBe(true);
    const axe = await new AxeBuilder({
      page: page as unknown as ConstructorParameters<typeof AxeBuilder>[0]["page"]
    })
      .withTags(WCAG_22_AA_TAGS)
      .analyze();
    expect(axe.violations).toEqual([]);
    await page.screenshot({
      path: test.info().outputPath("manual-flow-editor-mobile.png"),
      fullPage: true
    });
    await txt.scrollIntoViewIfNeeded();
    await page.screenshot({
      path: test.info().outputPath("manual-flow-inputs-mobile.png"),
      fullPage: true
    });
    await page.getByRole("button", { name: "Spara steget", exact: true }).click();
    const ownText = page.getByRole("textbox", { name: /^Egen text till steget/ });
    await expect(ownText).toHaveAttribute("aria-invalid", "true");
    await expect(ownText).toBeFocused();
    await expect(ownText).toHaveAccessibleDescription(/Steget tar emot filer när flödet körs, men/);
    await ownText.fill("Det manuella flödet fungerar.\n");
    await page.getByRole("button", { name: "Infoga variabel", exact: true }).click();
    await page.getByText("Text från uppladdade filer", { exact: true }).click();
    await expect(ownText).toHaveValue("Det manuella flödet fungerar.\n{{step_input.text}}");
    await page.getByRole("button", { name: "Spara steget", exact: true }).click();
    await expect(page.getByText("Steget är sparat.", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Alla steg", exact: true }).click();
    await expect(page).toHaveURL(flowUrl);
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.getByRole("button", { name: "Publicera", exact: true }).click();
    await expect(page.getByRole("button", { name: "Kör flödet", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Kör flödet", exact: true }).click();
    const run = page.getByRole("dialog", { name: `Kör ${flowName}` });
    await run.locator('input[type="file"]').setInputFiles({
      name: "underlag.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("Testunderlag")
    });
    await expect(run.getByText("Uppladdad, 12 B", { exact: true })).toBeVisible();
    const runName = uniqueName("Manuell körning");
    await run.getByRole("textbox", { name: /^Namn i listan över körningar/ }).fill(runName);
    await run.getByRole("button", { name: "Kontrollera uppgifter", exact: true }).click();
    await expect(
      run.getByRole("heading", { name: "Det här följer med i körningen" })
    ).toBeVisible();
    await page.screenshot({
      path: test.info().outputPath("manual-flow-run-review-desktop.png"),
      fullPage: true
    });
    const reviewAxe = await new AxeBuilder({
      page: page as unknown as ConstructorParameters<typeof AxeBuilder>[0]["page"]
    })
      .withTags(WCAG_22_AA_TAGS)
      .analyze();
    expect(reviewAxe.violations).toEqual([]);
    await run.getByRole("button", { name: "Starta körningen", exact: true }).click();
    await expect(page).toHaveURL(/\/runs\/[^/?]+$/);
    const runUrl = page.url();
    await expect(page.getByRole("heading", { name: runName, exact: true })).toBeVisible();
    await expect(page.getByText(/Det manuella flödet fungerar\./).first()).toBeVisible({
      timeout: 60_000
    });
    // Beside the chat the six columns need a full-width window; the phone's list is checked below.
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto(`${flowUrl}?tab=runs`);
    await expect(page.getByRole("link", { name: runName, exact: true })).toBeVisible();
    await expect(page.getByRole("columnheader", { name: "Användning", exact: true })).toBeVisible();
    const historyRow = page.getByRole("row").filter({
      has: page.getByRole("link", { name: runName, exact: true })
    });
    const historyUsage = historyRow.getByText("Ingen registrerad användning", { exact: true });
    await expect(historyUsage).toBeVisible();
    await page.screenshot({
      path: test.info().outputPath("flow-run-history-desktop.png"),
      fullPage: true
    });
    await historyUsage.scrollIntoViewIfNeeded();
    await expect(historyUsage).toBeInViewport();
    await page.screenshot({
      path: test.info().outputPath("flow-run-history-usage-desktop.png"),
      fullPage: true
    });
    await page.setViewportSize({ width: 320, height: 844 });
    await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      .toBe(true);
    await expect(page.locator("html")).toHaveClass(/dark/);
    // A phone lists the runs instead of the table (runs-list.tsx): the run, how it went, and
    // who started it and for how long. Usage is what only a wide screen has room for; the
    // table row above checks it.
    const historyItem = page
      .getByRole("list", { name: "Körningar", exact: true })
      .getByRole("listitem")
      .filter({ has: page.getByRole("link", { name: runName, exact: true }) });
    await expect(historyItem.getByText("Klar", { exact: true })).toBeVisible();
    await expect(historyItem.getByText(/^.+ · .+$/)).toBeVisible();
    await expect(page.getByRole("columnheader", { name: "Användning", exact: true })).toHaveCount(
      0
    );
    await expect(
      historyItem.getByText("Ingen registrerad användning", { exact: true })
    ).toHaveCount(0);
    const historyLink = historyItem.getByRole("link", { name: runName, exact: true });
    await historyLink.scrollIntoViewIfNeeded();
    await expect(historyLink).toBeInViewport();
    await page.screenshot({
      path: test.info().outputPath("flow-run-history-mobile-dark.png"),
      fullPage: true
    });
    const historyAxe = await new AxeBuilder({
      page: page as unknown as ConstructorParameters<typeof AxeBuilder>[0]["page"]
    })
      .withTags(WCAG_22_AA_TAGS)
      .analyze();
    expect(historyAxe.violations).toEqual([]);
    await historyLink.click();
    await expect(page).toHaveURL(runUrl);
    // A phone shows the result first and folds the steps under it (run-page.tsx FoldSection);
    // the attempts sit in the folded evidence, loaded on request.
    const steps = page.getByRole("region", { name: "Steg", exact: true });
    const stepsFold = steps.getByRole("button", { name: "Steg", exact: true });
    await expect(stepsFold).toHaveAttribute("aria-expanded", "false");
    await stepsFold.click();
    await expect(stepsFold).toHaveAttribute("aria-expanded", "true");
    await page.getByRole("button", { name: "Bevisunderlag", exact: true }).click();
    await page.getByRole("button", { name: "Visa bevisunderlag", exact: true }).click();
    const attemptDetails = page.getByRole("button", { name: "Detaljer för försök 1", exact: true });
    await attemptDetails.focus();
    await page.keyboard.press("Enter");
    await expect(attemptDetails).toHaveAttribute("aria-expanded", "true");
    await expect(attemptDetails).toBeFocused();
    await expect(page.getByRole("button", { name: "Kopiera försök 1", exact: true })).toBeVisible();
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      .toBe(true);
    await page.screenshot({
      path: test.info().outputPath("flow-attempt-details-mobile-dark.png"),
      fullPage: true
    });
    await page.keyboard.press("Enter");
    await expect(attemptDetails).toHaveAttribute("aria-expanded", "false");
    await expect(attemptDetails).toBeFocused();
  }
);
