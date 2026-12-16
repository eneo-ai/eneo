import type { Page } from "@playwright/test";
import type { Schema } from "../src/lib/api/models";
import { expect, test } from "./csp";
import { apiPost, apiRequest, collectAssetFailures, productionAsset, uniqueName } from "./helpers";

test.skip(!process.env.E2E_BASE_URL, "Requires the FastAPI-served production Vite build.");

/** A draft flow with one manual step, opened at that step's editor. */
async function openDraftStep(page: Page, spaceName: string) {
  await page.goto("/spaces/list");
  const spaceId = await apiPost(page, "/spaces/", { name: uniqueName(spaceName) });
  const flow = await apiRequest<Schema<"FlowPublic">>(page, "/flows/", {
    method: "POST",
    body: { space_id: spaceId, name: uniqueName("E2E draft") }
  });
  const saved = await apiRequest<Schema<"FlowPublic">>(page, `/flows/${flow.id}/editor/`, {
    method: "PATCH",
    body: {
      expected_revision: flow.draft_revision,
      definition: {},
      new_steps: [
        {
          name: "Manuellt steg",
          assistant: {},
          configuration: {
            input_source: "flow_input",
            input_type: "text",
            output_mode: "pass_through",
            output_type: "text"
          }
        }
      ]
    } satisfies Schema<"FlowEditorUpdateRequest">
  });
  await page.goto(`/spaces/${spaceId}/flows/${flow.id}?step=${saved.steps[0]!.id}`);
  return flow;
}

test.describe("a touch workspace", () => {
  test.use({ viewport: { width: 820, height: 1040 }, hasTouch: true, isMobile: true });

  test(
    "keeps a step field visible across a keyboard-sized resize",
    { tag: "@vite" },
    async ({ page }) => {
      await openDraftStep(page, "E2E tablet flow");
      const name = page.getByRole("textbox", { name: /^Stegnamn/ });
      await name.tap();
      await name.fill("Osparat steg");
      await page.setViewportSize({ width: 820, height: 430 });
      await expect(name).toBeFocused();
      await expect(name).toBeInViewport({ ratio: 0.99 });
      await page.getByRole("tab", { name: "Chatten" }).tap();
      await page.setViewportSize({ width: 600, height: 900 });
      await page.getByRole("tab", { name: "Definition" }).tap();
      await expect(name).toHaveValue("Osparat steg");
    }
  );
});

test(
  "keeps a flow draft on Stay and confirms a missing-chunk departure once",
  { tag: "@vite" },
  async ({ page }, info) => {
    const flow = await openDraftStep(page, "E2E flow navigation");
    const name = page.getByRole("textbox", { name: /^Stegnamn/ });
    await name.fill("Osparat steg");
    const originalUrl = page.url();

    const missing = productionAsset("src/routes/_app/admin/users.tsx?tsr-split=component");
    const unexpected = collectAssetFailures(page, new Set([missing]));
    let missingRequests = 0;
    let reloads = 0;
    const nativePrompts: string[] = [];
    page.on("request", (request) => {
      if (request.isNavigationRequest() && request.frame() === page.mainFrame()) reloads++;
    });
    page.on("dialog", async (dialog) => {
      nativePrompts.push(dialog.type());
      await dialog.dismiss();
    });
    // The first import is gone, as after deployment; the recovered document can load its route.
    await page.route(
      (url) => url.pathname === missing,
      async (route) => {
        missingRequests++;
        if (missingRequests === 1) {
          await route.fulfill({
            status: 404,
            contentType: "text/plain",
            body: "Removed deployment asset"
          });
        } else await route.continue();
      }
    );
    async function openUsers() {
      await page.getByRole("button", { name: "Sök", exact: true }).click();
      const palette = page.getByRole("dialog", { name: /^(Sök i Eneo|Search Eneo)$/ });
      await palette.getByRole("combobox").fill("Användare");
      await palette
        .getByRole("option", { name: "Administration › Användare", exact: true })
        .click();
    }
    await openUsers();
    const confirmation = page.getByRole("alertdialog", {
      name: "Lämna steget utan att spara?",
      exact: true
    });
    await confirmation.getByRole("button", { name: "Fortsätt redigera", exact: true }).click();
    // A retained frame is insufficient: Stay must leave the editor usable after pending work settles.
    await page.waitForTimeout(1_000);
    await expect(page).toHaveURL(originalUrl);
    await expect(name).toBeEditable();
    await expect(name).toHaveValue("Osparat steg");
    expect(missingRequests).toBe(0);
    expect(reloads).toBe(0);
    await name.fill("Osparat steg med fortsättning");
    await page.screenshot({ path: info.outputPath("flow-draft-after-stay.png"), fullPage: true });

    await openUsers();
    await confirmation.getByRole("button", { name: "Lämna utan att spara", exact: true }).click();
    await expect(page).toHaveURL(/\/admin\/users$/);
    await expect(page.getByRole("button", { name: /skapa användare|create user/i })).toBeEnabled();
    expect(nativePrompts).toEqual([]);
    expect(reloads).toBe(1);
    expect(missingRequests).toBe(2);
    expect(unexpected).toEqual([]);
    const unchanged = await apiRequest<Schema<"FlowPublic">>(page, `/flows/${flow.id}/`);
    expect(unchanged.steps[0]!.user_description).toBe("Manuellt steg");
    await info.attach("flow-departure-observation", {
      contentType: "application/json",
      body: JSON.stringify({ missingRequests, reloads, nativePrompts })
    });
  }
);

test(
  "publishes only the saved draft: unsaved step edits hold Publicera back and say why",
  { tag: "@vite" },
  async ({ page }) => {
    const flow = await openDraftStep(page, "E2E publish while editing");
    const isPublish = (url: string) => new URL(url).pathname.endsWith(`/flows/${flow.id}/publish/`);
    const publishes: string[] = [];
    page.on("request", (request) => {
      if (isPublish(request.url())) publishes.push(request.method());
    });
    const name = page.getByRole("textbox", { name: /^Stegnamn/ });
    await name.fill("Osparat steg");
    await page.getByRole("button", { name: "Publicera", exact: true }).click();
    await expect(
      page.getByText(
        "Spara eller avbryt dina ändringar innan du publicerar. Bara det som är sparat publiceras.",
        { exact: true }
      )
    ).toBeVisible();
    await expect(name).toHaveValue("Osparat steg");
    expect(publishes).toEqual([]);
    const draft = await apiRequest<Schema<"FlowPublic">>(page, `/flows/${flow.id}/`);
    expect(draft.published_version).toBeNull();

    // Saved, the same press publishes the draft that is now stored.
    await page.getByRole("button", { name: "Spara steget", exact: true }).click();
    await expect(page.getByText("Steget är sparat.", { exact: true })).toBeVisible();
    const publish = page.waitForRequest((request) => isPublish(request.url()));
    await page.getByRole("button", { name: "Publicera", exact: true }).click();
    expect((await publish).method()).toBe("POST");
  }
);
