// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp, testQueryClient } from "@/test/render";
import type { Schema } from "@/lib/api/models";
import { SHAREPOINT_APP_KEY, TENANT_INTEGRATIONS_KEY } from "./integrations";
import { AdminIntegrationsPage } from "./admin-integrations-page";

const api = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn(), DELETE: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});
const ok = (data: unknown) => Promise.resolve({ data, response: new Response("{}") });
const unavailable = () =>
  Promise.resolve({
    error: { message: "Unavailable" },
    response: new Response("{}", { status: 503 })
  });
const app: Schema<"TenantSharePointAppPublic"> = {
  id: "app",
  tenant_id: "tenant",
  client_id: "client",
  configuration_revision: "11111111-2222-4333-8444-555555555555",
  client_secret_masked: "****1234",
  tenant_domain: "example.onmicrosoft.com",
  is_active: true,
  auth_method: "tenant_app",
  certificate_path: null,
  created_by: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z"
};
const provider = (integration_type: string, name: string) => ({
  id: `${integration_type}-link`,
  integration_id: integration_type,
  name,
  description: "This integration enables the seamless import knowledge",
  integration_type,
  is_linked_to_tenant: true
});

function show(read: () => Promise<unknown>) {
  api.GET.mockImplementation((path: string) =>
    path === "/api/v1/admin/sharepoint/app" ? read() : ok([])
  );
  const queryClient = testQueryClient();
  queryClient.setQueryData(TENANT_INTEGRATIONS_KEY, [
    provider("sharepoint", "Sharepoint"),
    provider("confluence", "Confluence")
  ]);
  renderInApp(<AdminIntegrationsPage />, { queryClient });
  return { queryClient, card: screen.getByRole("region", { name: "SharePoint" }) };
}

it("presents SharePoint with its logo and translated description, and never links or unlinks it", async () => {
  const { card } = show(() => ok(null));
  expect(await within(card).findByRole("button", { name: "Konfigurera" })).toBeTruthy();
  expect(
    card.querySelector('img[src="/integration-logos/sharepoint.png"]')?.getAttribute("alt")
  ).toBe("");
  expect(
    within(card).getByText(
      "Importera dokument och filer från SharePoint-siter och OneDrive till Eneo."
    )
  ).toBeTruthy();
  expect(within(card).getByText("Inte konfigurerad")).toBeTruthy();
  // The backend's English description and the other providers stay out.
  expect(screen.queryByText(/seamless import/)).toBeNull();
  expect(screen.queryByText("Confluence")).toBeNull();
  expect(screen.queryByRole("button", { name: "SharePoint-uppsättningsdemo" })).toBeNull();
  // Unlinking the tenant integration cascades to every imported source.
  expect(screen.queryByRole("button", { name: /^(Aktivera|Inaktivera)$/ })).toBeNull();
  expect(
    screen.getByRole("heading", { level: 2, name: "Hur integrationer fungerar" })
  ).toBeTruthy();
  await expectNoAxeViolations(document.body);
});

it("keeps configuration controls out of initial loading, then shows a genuine unconfigured state", async () => {
  let finish!: (value: unknown) => void;
  const { card } = show(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      })
  );
  expect(within(card).getByText("Laddar konfiguration...")).toBeTruthy();
  expect(within(card).queryByRole("button", { name: "Konfigurera" })).toBeNull();
  await act(async () => {
    finish({ data: null, response: new Response("{}") });
  });
  expect(await within(card).findByRole("button", { name: "Konfigurera" })).toBeTruthy();
  expect(within(card).queryByRole("region", { name: "Anslutningens hälsa" })).toBeNull();
});

it("retries an initial config error without presenting it as an unconfigured app", async () => {
  let failed = true;
  const { card } = show(() => (failed ? unavailable() : ok(null)));
  const retry = await within(card).findByRole("button", { name: /Försök igen/ });
  expect(within(card).queryByRole("button", { name: "Konfigurera" })).toBeNull();
  expect(within(card).queryByText("Inte konfigurerad")).toBeNull();
  failed = false;
  fireEvent.click(retry);
  expect(await within(card).findByRole("button", { name: "Konfigurera" })).toBeTruthy();
});

it.each([
  ["ok", "Inloggning verifierad"],
  ["error", "Inloggningsproblem"],
  ["unknown", "Inloggning inte verifierad än"]
] as const)(
  "keeps configured %s health on screen when a refresh fails",
  async (auth_status, label) => {
    let failed = false;
    const { queryClient, card } = show(() =>
      failed ? unavailable() : ok({ ...app, auth_status })
    );
    expect(await within(card).findByText(label)).toBeTruthy();
    expect(within(card).getByText("Organisation konfigurerad")).toBeTruthy();
    expect(within(card).getByRole("region", { name: "Anslutningens hälsa" })).toBeTruthy();
    failed = true;
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: SHAREPOINT_APP_KEY });
    });
    await waitFor(() =>
      expect(within(card).getByRole("button", { name: /Försök igen/ })).toBeTruthy()
    );
    expect(within(card).getByText(label)).toBeTruthy();
    expect(
      within(card).getAllByRole("button", { name: "Uppdatera konfiguration" }).length
    ).toBeGreaterThan(0);
    expect(within(card).queryByRole("button", { name: "Konfigurera" })).toBeNull();
  }
);

it("tints the card's own heading only once the health section is under it", async () => {
  let configured = false;
  const { queryClient, card } = show(() => ok(configured ? { ...app, auth_status: "ok" } : null));
  await within(card).findByRole("button", { name: "Konfigurera" });
  const heading = card.firstElementChild!;
  // Alone in the card, a tinted heading would turn the whole card grey.
  expect(heading.className).not.toContain("bg-ax-muted");
  configured = true;
  await act(async () => {
    await queryClient.invalidateQueries({ queryKey: SHAREPOINT_APP_KEY });
  });
  await within(card).findByRole("region", { name: "Anslutningens hälsa" });
  expect(heading.classList).toContain("wide:bg-ax-muted");
});

it("deletes the app from the card's menu, and focus lands on Konfigurera", async () => {
  let configured = true;
  const { card } = show(() => ok(configured ? { ...app, auth_status: "ok" } : null));
  await within(card).findByText("Inloggning verifierad");
  await expectNoAxeViolations(document.body);

  const trigger = within(card).getByRole("button", { name: "Fler åtgärder för SharePoint" });
  trigger.focus();
  // jsdom does not turn Enter into a click; Astryx opens menus on the key.
  fireEvent.keyDown(trigger, { key: "Enter" });
  const menu = document.getElementById(trigger.getAttribute("aria-controls")!)!;
  fireEvent.click(within(menu).getByRole("menuitem", { name: "Ta bort integration" }));

  const dialog = await screen.findByRole("dialog", { name: "Ta bort integration" });
  api.DELETE.mockImplementation(() => {
    configured = false;
    return ok(null);
  });
  fireEvent.change(within(dialog).getByLabelText(/DELETE/), { target: { value: "DELETE" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Permanent borttagning" }));

  await waitFor(() =>
    expect(api.DELETE).toHaveBeenCalledWith("/api/v1/admin/sharepoint/app", {
      params: { query: { expected_revision: app.configuration_revision } }
    })
  );
  const configure = await within(card).findByRole("button", { name: "Konfigurera" });
  await waitFor(() => expect(document.activeElement).toBe(configure));
  expect(within(card).queryByRole("button", { name: "Fler åtgärder för SharePoint" })).toBeNull();
});

it("does not retarget a deletion or reuse its confirmation after a refetch", async () => {
  let current = app;
  const { card, queryClient } = show(() => ok(current));
  const openDelete = async () => {
    const trigger = await within(card).findByRole("button", {
      name: "Fler åtgärder för SharePoint"
    });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "Enter" });
    const menu = document.getElementById(trigger.getAttribute("aria-controls")!)!;
    fireEvent.click(within(menu).getByRole("menuitem", { name: "Ta bort integration" }));
    return screen.findByRole("dialog", { name: "Ta bort integration" });
  };
  const dialog = await openDelete();
  fireEvent.change(within(dialog).getByLabelText(/DELETE/), { target: { value: "DELETE" } });
  current = { ...app, id: "new", configuration_revision: "replacement" };
  await act(async () => {
    await queryClient.invalidateQueries({ queryKey: SHAREPOINT_APP_KEY });
  });
  api.DELETE.mockResolvedValueOnce({
    error: { detail: "changed" },
    response: new Response("{}", { status: 409 })
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Permanent borttagning" }));
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "Ta bort integration" })).toBeNull()
  );
  expect(api.DELETE).toHaveBeenCalledTimes(1);
  expect(api.DELETE).toHaveBeenCalledWith("/api/v1/admin/sharepoint/app", {
    params: { query: { expected_revision: app.configuration_revision } }
  });
  const next = await openDelete();
  expect((within(next).getByLabelText(/DELETE/) as HTMLInputElement).value).toBe("");
});
