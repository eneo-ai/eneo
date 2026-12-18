import { expect, test } from "./csp";
import { apiPost, uniqueName } from "./helpers";
import { selectedProbe } from "./selected-probe";
import { controlName } from "./responsive-measure";

test("widget policy inputs line up across different amounts of help text and stack on phones", async ({
  page
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/admin/widgets?tab=policy");
  const limits = page.getByRole("tabpanel").getByRole("spinbutton");
  await expect(limits).toHaveCount(3);
  await page.evaluate(() => document.fonts.ready);
  const positions = () =>
    limits.evaluateAll((inputs) =>
      inputs.map((input) => {
        const { x, y } = input.getBoundingClientRect();
        return { x: Math.round(x), y: Math.round(y) };
      })
    );

  const desktop = await positions();
  expect(new Set(desktop.map(({ y }) => y)).size).toBe(1);
  expect(new Set(desktop.map(({ x }) => x)).size).toBe(3);

  await page.setViewportSize({ width: 320, height: 568 });
  const phone = await positions();
  expect(new Set(phone.map(({ x }) => x)).size).toBe(1);
  expect(new Set(phone.map(({ y }) => y)).size).toBe(3);
});

test("the widget preview marks its scheme and stays inside narrow editors", async ({ page }) => {
  await page.goto("/spaces/list");
  const space = await apiPost(page, "/spaces/", { name: uniqueName("Widget preview") });
  const assistant = await apiPost(page, `/spaces/${space}/applications/assistants/`, {
    name: uniqueName("Besökschatt")
  });
  await apiPost(page, `/spaces/${space}/widgets/`, {
    name: uniqueName("Widget"),
    target_id: assistant
  });
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto(`/spaces/${space}/assistants/${assistant}/widget`);
  const frame = page.getByTitle("Förhandsgranskning av chattwidgeten");
  await expect(frame).toBeVisible();
  await page.getByRole("button", { name: "Mobilbredd", exact: true }).click();
  const schemes = page.getByRole("group", { name: "Färgschema i förhandsgranskningen" });
  const schemeKey = await schemes.evaluate(controlName);
  const theme = await page.evaluate(() =>
    document.documentElement.dataset.theme === "dark" ? "dark" : "light"
  );
  for (const name of ["Ljust", "Mörkt", "Automatiskt"]) {
    const choice = schemes.getByRole("button", { name, exact: true });
    await choice.click();
    await expect(choice).toHaveAttribute("aria-pressed", "true");
    await expect
      .poll(async () => {
        const findings = await selectedProbe(page, {
          viewport: { width: 320, height: 568 },
          theme,
          touch: true
        });
        return findings.filter(
          ({ key }) => key === `selected ${schemeKey}` || key === `pressed ${schemeKey}`
        );
      })
      .toEqual([]);
  }
  for (const width of [320, 390, 820]) {
    await page.setViewportSize({ width, height: 844 });
    await expect
      .poll(() =>
        frame.evaluate((element) => {
          const panel = element.parentElement!.getBoundingClientRect();
          const preview = element.getBoundingClientRect();
          return (
            preview.left >= panel.left &&
            preview.right <= panel.right &&
            preview.left >= 0 &&
            preview.right <= window.innerWidth &&
            document.documentElement.scrollWidth <= window.innerWidth
          );
        })
      )
      .toBe(true);
  }
});
