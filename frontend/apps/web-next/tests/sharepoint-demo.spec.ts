import type { Locator } from "@playwright/test";
import { expect, test } from "./csp";
import { createSpace, uniqueName } from "./helpers";
import m from "../src/lib/i18n/messages/sv.json";

async function fillCredentials(dialog: Locator) {
  await dialog
    .getByRole("textbox", { name: new RegExp("^" + m.client_id) })
    .fill("00000000-0000-4000-8000-000000000001");
  await dialog.locator("input[type=password]").first().fill("demo-only");
  await dialog.locator("input[type=password]").nth(1).fill("demo-only");
  await dialog
    .getByRole("textbox", { name: new RegExp("^" + m.tenant_id_or_domain) })
    .fill("demo.invalid");
}

test("walks through admin setup and imports from the 24-column development catalog", async ({
  page
}, testInfo) => {
  const space = await createSpace(page, uniqueName("E2E SharePoint-demo"));
  const writes: string[] = [];
  const liveCalls: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (
      url.hostname.endsWith("microsoftonline.com") ||
      url.hostname === "graph.microsoft.com" ||
      /\/integrations\/[^/]+\/(?:preview|sharepoint\/(?:tree|search))\//.test(url.pathname)
    )
      liveCalls.push(url.pathname);
    if (
      request.method() !== "GET" &&
      /\/admin\/sharepoint\/|\/knowledge\/integrations\/add\//.test(url.pathname)
    )
      writes.push(url.pathname);
  });
  const shot = async (name: string) => {
    await page.mouse.move(1, 1);
    await page.screenshot({ path: testInfo.outputPath(name + ".png"), animations: "disabled" });
  };
  const dialog = page.getByRole("dialog");
  const scenario = dialog.getByRole("combobox", { name: m.sharepoint_fixture_scenario_label });
  async function switchTo(label: string) {
    await scenario.click();
    await page.getByRole("option", { name: label, exact: true }).click();
  }
  await page.setViewportSize({ width: 1080, height: 840 });
  await page.goto("/admin/integrations");
  await page.getByRole("button", { name: m.sharepoint_setup_fixture_open, exact: true }).click();
  await switchTo(m.sharepoint_setup_fixture_scenario_connection_error);
  await fillCredentials(dialog);
  await dialog.getByRole("button", { name: m.sharepoint_fixture_simulate_sign_in }).click();
  await expect(
    dialog
      .getByText(m.sharepoint_auth_guidance_invalid_client, { exact: true })
      .and(dialog.locator(":not([role='status'])"))
  ).toBeVisible();
  await switchTo(m.sharepoint_setup_fixture_scenario_fresh);
  await fillCredentials(dialog);
  await dialog.getByRole("button", { name: m.sharepoint_fixture_simulate_sign_in }).click();
  await dialog.getByRole("button", { name: m.sharepoint_health_test_title }).click();
  await expect(dialog.getByText(m.sharepoint_stored_connection_ok)).toBeVisible();
  await expect(dialog.getByText(m.sharepoint_auth_status_ok, { exact: true })).toBeVisible();
  await shot("demo-admin");
  await dialog.getByRole("button", { name: m.sharepoint_reauth_with_microsoft }).click();
  await switchTo(m.sharepoint_setup_fixture_scenario_connection_error);
  await switchTo(m.sharepoint_setup_fixture_scenario_fresh);
  await dialog.getByRole("radio", { name: m.tenant_app_option }).check();
  await fillCredentials(dialog);
  await dialog.getByRole("button", { name: m.test_connection, exact: true }).click();
  await expect(
    dialog.getByText(m.sharepoint_setup_fixture_test_success_details, { exact: true })
  ).toBeVisible();
  await dialog.getByRole("button", { name: m.sharepoint_fixture_simulate_save }).click();
  await expect(dialog.getByText(m.current_configuration, { exact: true })).toBeVisible();
  await switchTo(m.sharepoint_setup_fixture_scenario_configured);
  await dialog.getByRole("button", { name: m.update_secret }).click();
  await dialog.locator("input[type=password]").first().fill("replacement-demo-only");
  await dialog.locator("input[type=password]").nth(1).fill("replacement-demo-only");
  await dialog.getByRole("button", { name: m.sharepoint_fixture_simulate_save }).click();
  await dialog.getByRole("button", { name: m.delete_sharepoint_app }).click();
  await dialog.getByRole("textbox").fill("DELETE");
  await dialog.getByRole("button", { name: m.permanent_delete }).click();
  await expect(dialog).toHaveCount(0);

  await page.goto(space + "/knowledge?tab=integrations");
  await page.getByRole("button", { name: m.sharepoint_fixture_open, exact: true }).click();
  await switchTo(m.sharepoint_fixture_scenario_empty);
  await expect(dialog.getByText(m.no_matching_sites_found)).toBeVisible();
  await switchTo(m.sharepoint_fixture_scenario_large_tenant);
  await expect(
    dialog.getByRole("group", { name: m.sharepoint_available_sources }).getByRole("button")
  ).toHaveCount(153);
  await switchTo(m.sharepoint_fixture_scenario_representative);
  await dialog.getByRole("button", { name: "Dokumentcenter – metadatatungt bibliotek" }).click();
  const file = dialog.getByRole("listitem").filter({
    has: page.getByRole("checkbox", { name: "Protokoll socialnämnden 2026-08-27.pdf" })
  });
  await expect(file.locator("dt")).toHaveCount(24);
  await expect(file.getByText("SN 2026/0001", { exact: true })).toBeVisible();
  await shot("demo-metadata-desktop");
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  await shot("demo-metadata-mobile");
  await page.setViewportSize({ width: 320, height: 680 });
  await page.emulateMedia({ colorScheme: "dark" });
  expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  await expect(file.locator("dt")).toHaveCount(24);
  await file.locator("dt").last().scrollIntoViewIfNeeded();
  await shot("demo-dark-mobile");
  await page.emulateMedia({ colorScheme: "light" });
  await page.setViewportSize({ width: 1080, height: 840 });
  const routines = dialog
    .getByRole("listitem")
    .filter({ has: page.getByRole("checkbox", { name: "Rutiner", exact: true }) });
  await routines.getByRole("button", { name: m.open_folder }).click();
  const routine = dialog
    .getByRole("listitem")
    .filter({ has: page.getByRole("checkbox", { name: "Rutin för larm inom hemtjänsten.docx" }) });
  await expect(routine.locator("dt")).toHaveCount(24);
  await expect(routine.getByText("Medarbetare, Chefer", { exact: true })).toBeVisible();
  await dialog
    .getByRole("navigation")
    .getByRole("button", { name: "Dokumentcenter – metadatatungt bibliotek" })
    .click();
  await dialog.getByRole("searchbox").fill("hemtjänst");
  const match = dialog
    .getByRole("listitem")
    .filter({ has: page.getByRole("checkbox", { name: "Rutin för larm inom hemtjänsten.docx" }) });
  await expect(match.locator("dt")).toHaveCount(24);
  await expect(match.locator("dd mark").first()).toBeVisible();
  await dialog.getByRole("button", { name: /Filtrera på dokumentegenskaper/ }).click();
  await expect(page.getByRole("combobox", { name: "Dokumenttyp", exact: true })).toBeVisible();
  await shot("demo-filters");
  await page.getByRole("combobox", { name: "Dokumenttyp", exact: true }).click();
  await page.getByRole("option", { name: "Rutin", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "Ta bort filtret Dokumenttyp" })).toBeVisible();
  await expect(match.locator("dt")).toHaveCount(24);
  await shot("demo-search");
  await match.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: m.sharepoint_fixture_simulate_import }).click();
  await expect(
    dialog.getByRole("heading", { name: m.sharepoint_fixture_simulation_complete_title })
  ).toBeFocused();
  await shot("demo-receipt");
  await dialog.getByRole("button", { name: m.close, exact: true }).last().click();
  await page.goto(space + "/knowledge?sharepoint_fixture=unknown");
  await page
    .getByRole("main")
    .getByRole("button", { name: m.import_knowledge, exact: true })
    .click();
  await expect(dialog.getByText(m.sharepoint_fixture_scenario_invalid)).toBeVisible();
  await switchTo(m.sharepoint_fixture_scenario_representative);
  await expect(
    dialog.getByRole("group", { name: m.sharepoint_available_sources }).getByRole("button")
  ).toHaveCount(13);
  expect(liveCalls).toEqual([]);
  expect(writes).toEqual([]);
});

test("repairs only the practice source, after a simulated admin save and full sync", async ({
  page
}, testInfo) => {
  const space = await createSpace(page, uniqueName("E2E SharePoint recovery"));
  const writes: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (
      url.hostname.endsWith("microsoftonline.com") ||
      url.hostname === "graph.microsoft.com" ||
      (request.method() !== "GET" &&
        /\/api\/v1\/.*(?:sharepoint|integrations|jobs)/.test(url.pathname))
    ) {
      writes.push(request.method() + " " + url.pathname);
    }
  });
  const source = page.getByRole("region", { name: m.sharepoint_demo_source_title });
  const dialog = page.getByRole("dialog");
  const sourceUrl = space + "/knowledge?sharepoint_fixture=recovery";
  const picture = async (name: string) => {
    await page.mouse.move(1, 1);
    await page.screenshot({ path: testInfo.outputPath(name + ".png"), animations: "disabled" });
  };

  await page.setViewportSize({ width: 1080, height: 840 });
  await page.goto(space + "/knowledge?tab=integrations");
  await page.getByRole("button", { name: m.sharepoint_fixture_open, exact: true }).click();
  await dialog.getByRole("link", { name: m.sharepoint_demo_open_source }).click();
  await expect(
    source.getByText(m.integration_source_state_attention, { exact: true })
  ).toBeVisible();
  await expect(source.getByRole("button", { name: m.sharepoint_demo_sync })).toHaveCount(0);
  await picture("recovery-before");
  await source.getByRole("link", { name: m.sharepoint_demo_open_admin }).click();
  const scenario = dialog.getByRole("combobox", { name: m.sharepoint_fixture_scenario_label });
  await scenario.click();
  await page
    .getByRole("option", { name: m.sharepoint_setup_fixture_scenario_connection_error })
    .click();
  await fillCredentials(dialog);
  await dialog.getByRole("button", { name: m.sharepoint_fixture_simulate_sign_in }).click();
  await expect(
    dialog
      .getByText(m.sharepoint_auth_guidance_invalid_client, { exact: true })
      .and(dialog.locator(":not([role='status'])"))
  ).toBeVisible();
  await page.goto(sourceUrl);
  await expect(source.getByText(m.sharepoint_demo_needs_setup)).toBeVisible();
  await source.getByRole("link", { name: m.sharepoint_demo_open_admin }).click();
  await fillCredentials(dialog);
  await dialog.getByRole("button", { name: m.sharepoint_fixture_simulate_sign_in }).click();
  await dialog.getByRole("link", { name: m.sharepoint_demo_open_source }).click();
  await expect(page).toHaveURL(new RegExp(space + "/knowledge"));
  await expect(
    source.getByText(m.integration_source_state_attention, { exact: true })
  ).toBeVisible();
  await expect(source.getByText(m.sharepoint_demo_needs_sync)).toBeVisible();
  await picture("recovery-connected");
  await page.setViewportSize({ width: 320, height: 680 });
  const sync = source.getByRole("button", { name: m.sharepoint_demo_sync });
  await sync.focus();
  await page.keyboard.press("Enter");
  await expect(source.getByText(m.integration_source_state_ok, { exact: true })).toBeVisible();
  await expect(source.getByText(m.integration_source_state_attention)).toHaveCount(0);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    )
  ).toBeLessThanOrEqual(1);
  await page.reload();
  await expect(source.getByText(m.integration_source_state_ok, { exact: true })).toBeVisible();
  await page.setViewportSize({ width: 1080, height: 840 });
  await picture("recovery-after");
  await source.getByRole("button", { name: m.sharepoint_demo_reset }).click();
  await expect(source.getByText(m.sharepoint_demo_needs_setup)).toBeVisible();
  expect(writes).toEqual([]);
});
