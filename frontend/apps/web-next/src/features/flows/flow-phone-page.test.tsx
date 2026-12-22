// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Suspense } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import type { Permission } from "@/lib/auth/permissions";
import { renderInApp, testAppContext, testQueryClient } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import { flowPermissions, makeFlow } from "./flow-fixtures";
import { flowKeys, type FlowPublic } from "./flows-api";
import { FlowPage } from "./flow-page";

const searchParams = vi.hoisted(() => new URLSearchParams());
const router = vi.hoisted(() => ({ push: vi.fn(), refresh: vi.fn(), replace: vi.fn() }));
const api = vi.hoisted(() => ({
  GET: vi.fn(async (path: string, init?: { params?: { path?: { assistant_id?: string } } }) => {
    if (path === "/api/v1/flows/{id}/assistants/{assistant_id}/") {
      const { makeAssistant } = await import("./editor/testing/fixtures");
      return {
        data: makeAssistant({ id: init?.params?.path?.assistant_id }),
        response: new Response()
      };
    }
    if (path === "/api/v1/flows/{id}/suggestions/") {
      return {
        data: { flow_id: "flow-1", draft_revision: 4, items: [] },
        response: new Response()
      };
    }
    if (path === "/api/v1/flows/{id}/runs/") {
      return {
        data: {
          count: 0,
          items: [],
          has_more: false,
          status_counts: {
            queued: 0,
            running: 0,
            awaiting_review: 0,
            completed: 0,
            failed: 0,
            cancelled: 0
          }
        },
        response: new Response()
      };
    }
    if (path === "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}") {
      const space = { days: 90 };
      const effective = {
        state: "configured",
        source: "space",
        effective_days: 90,
        contributors: { space, flow: null }
      };
      return {
        data: { local_policy: null, inherited_policy: space, effective },
        response: new Response()
      };
    }
    if (path === "/api/v1/flows/{id}/run-contract/") {
      const { makeContract: contract } = await import("./runs/run-fixtures");
      return { data: contract(), response: new Response() };
    }
    return { data: undefined, response: new Response() };
  }),
  POST: vi.fn(async (path: string) => {
    if (path !== "/api/v1/flows/{id}/authoring-chat/") throw new Error(`Unexpected POST ${path}`);
    return { error: {}, response: new Response(null, { status: 503 }) };
  }),
  PATCH: vi.fn(),
  PUT: vi.fn(),
  DELETE: vi.fn()
}));

vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/navigation", () => ({
  useRouter: () => router,
  usePathname: () => "/",
  useSearchParams: () => searchParams,
  useSpaceSegments: () => []
}));
vi.mock("@/features/spaces/use-space", async () => {
  const { useSpaceFromQuery } = await import("@/features/spaces/testing/space-query");
  const { makeSpace: space } = await import("@/features/spaces/testing/space-fixture");
  return { useSpace: () => useSpaceFromQuery(() => space({})) };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderPhonePage(
  overrides: Partial<FlowPublic> = {},
  permissions: Permission[] = ["flows_view", "flows_run"],
  space: Record<string, unknown> = {}
) {
  setViewport("phone");
  const flow = makeFlow({
    published_version: 2,
    description: "Skriver ut mötet och gör ett protokoll.",
    input_type: "audio",
    output_type: "docx",
    permissions: flowPermissions({ can_edit: true, can_run: true, can_view_runs: true }),
    ...overrides
  });
  const queryClient = testQueryClient();
  queryClient.setQueryData(flowKeys.flow(flow.id), flow);
  queryClient.setQueryData(["spaces", "space-1"], makeSpace({ overrides: space }));
  return renderInApp(
    <Suspense>
      <FlowPage flowId={flow.id} />
    </Suspense>,
    {
      queryClient,
      // The flow routes exist only where the tenant has flows.
      appContext: testAppContext({ permissions, featureFlags: { federation: false, flows: true } })
    }
  );
}

describe("FlowPage on a phone", () => {
  it("shows what the flow is, what it takes and gives, its runs and a docked button to run it", async () => {
    const { container } = renderPhonePage();
    expect(await screen.findByRole("heading", { level: 1, name: "Medborgarbrev" })).toBeTruthy();
    expect(screen.getByText("Tar emot ljudfiler · Resultat: Word-dokument")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Körningar" })).toBeTruthy();
    const docked = screen.getByRole("group", { name: "Åtgärder för flödet" });
    expect(within(docked).getByRole("button", { name: "Kör flödet" })).toBeTruthy();
    expect(
      within(document.querySelector("[data-phone-page-bar]")!)
        .getByRole("link", { name: /Flöden/ })
        .getAttribute("href")
    ).toBe("/spaces/space-1/flows");
    await expectNoAxeViolations(container);
  });

  it("puts the runs first and folds how the flow is set up, read only, below them", async () => {
    const { container } = renderPhonePage();
    expect(await screen.findByText("Publicerad, version 2")).toBeTruthy();
    const settings = await screen.findByRole("region", { name: "Inställningar" });
    const runs = screen.getByRole("heading", { name: "Körningar" });
    expect(runs.compareDocumentPosition(settings) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const toggle = within(settings).getByRole("button", { name: "Inställningar" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");

    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    // What the flow is for is said here, once; its name is the page's title, not a row.
    expect(within(settings).getByText("Skriver ut mötet och gör ett protokoll.")).toBeTruthy();
    expect(within(settings).queryByText("Namn", { selector: "dt" })).toBeNull();
    expect(within(settings).getAllByRole("button")).toEqual([toggle]);
    expect(within(settings).queryByRole("textbox")).toBeNull();
    await expectNoAxeViolations(container);
  });

  it.each([
    [
      "the space has a time",
      { space: { days: 90 }, flow: null },
      {},
      "Gallring: körningar kan tas bort automatiskt 90 dagar efter att de avslutades."
    ],
    [
      "the space has no time, though the flow has",
      { space: null, flow: { days: 30 } },
      {},
      "Gallring: inga körningar tas bort automatiskt."
    ],
    [
      "the space is personal",
      { space: { days: 90 }, flow: { days: 30 } },
      { personal: true },
      "Gallring: inga körningar tas bort automatiskt."
    ]
  ])(
    "says under the folded settings whether runs are removed when %s",
    async (_, contributors, space, line) => {
      const { container } = renderPhonePage(
        {
          run_history_retention: {
            state: "configured",
            source: contributors.flow ? "flow" : "space",
            effective_days: (contributors.flow ?? contributors.space)!.days,
            contributors
          }
        },
        undefined,
        space
      );
      const settings = await screen.findByRole("region", { name: "Inställningar" });
      const toggle = within(settings).getByRole("button", { name: "Inställningar" });
      const folded = within(settings).getByText(line);
      // Beside the toggle, not part of its name.
      expect(toggle.contains(folded)).toBe(false);
      await expectNoAxeViolations(container);
      // Open, the section says it in full and the line goes.
      fireEvent.click(toggle);
      expect(within(settings).queryByText(line)).toBeNull();
      expect(within(settings).getByRole("region", { name: "Gallring" })).toBeTruthy();
    }
  );

  it("puts the settings' sections a level under the page's title, as the toggle is no heading", async () => {
    renderPhonePage({
      input_type: "audio",
      metadata_json: { wizard: { transcription_enabled: true } }
    });
    const settings = await screen.findByRole("region", { name: "Inställningar" });
    fireEvent.click(within(settings).getByRole("button", { name: "Inställningar" }));
    expect(within(settings).getByRole("heading", { level: 2, name: "Gallring" })).toBeTruthy();
    expect(within(settings).queryByRole("heading", { level: 3 })).toBeNull();
  });

  it("puts the retention change right under the status line, before the explanation and the link", async () => {
    renderPhonePage(
      {
        run_history_retention: {
          state: "configured",
          source: "flow",
          effective_days: 30,
          contributors: { space: null, flow: { days: 30 } }
        }
      },
      ["flows_view", "flows_run", "retention_manage"]
    );
    const settings = await screen.findByRole("region", { name: "Inställningar" });
    fireEvent.click(within(settings).getByRole("button", { name: "Inställningar" }));
    const section = within(settings).getByRole("region", { name: "Gallring" });
    const order = [
      within(section).getByText("Inga körningar tas bort automatiskt."),
      within(section).getByRole("button", { name: "Ändra gallring" }),
      within(section).getByText(/^Ytan har ingen gallringstid/),
      within(section).getByRole("link", { name: "Sätt gallringstid i ytans inställningar" })
    ];
    for (const [before, after] of order.slice(0, -1).map((node, i) => [node, order[i + 1]!])) {
      expect(
        before!.compareDocumentPosition(after!) & Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy();
    }
  });

  it("puts the link to the space's settings on a line of its own under the space's time", async () => {
    renderPhonePage(
      {
        run_history_retention: {
          state: "configured",
          source: "space",
          effective_days: 90,
          contributors: { space: { days: 90 }, flow: null }
        }
      },
      ["flows_view", "flows_run", "retention_manage"]
    );
    const settings = await screen.findByRole("region", { name: "Inställningar" });
    fireEvent.click(within(settings).getByRole("button", { name: "Inställningar" }));
    const section = within(settings).getByRole("region", { name: "Gallring" });
    const link = within(section).getByRole("link", { name: "Ändra i ytans inställningar" });
    // Stacked by the layout on a phone, not by how much room the row has: a column.
    expect(link.parentElement!.classList.contains("flex-col")).toBe(true);
    // Turned sideways it is 844 px wide, and still a phone's layout.
    act(() => setViewport({ width: 844, height: 390, pointer: "coarse" }));
    const turned = within(section).getByRole("link", { name: "Ändra i ytans inställningar" });
    expect(turned.parentElement!.classList.contains("flex-col")).toBe(true);
    const status = within(section).getByText(
      "Körningar kan tas bort automatiskt 90 dagar efter att de avslutades."
    );
    const change = within(section).getByRole("button", { name: "Ändra gallring" });
    expect(status.compareDocumentPosition(change) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The uploaded files' time has its change in its own row, after the run's.
    const filesChange = within(section).getByRole("button", {
      name: "Ändra tid för uppladdade filer"
    });
    expect(within(section).getAllByRole("button")).toEqual([change, filesChange]);
  });

  it("offers the retention change, under the status line, to someone who may change it", async () => {
    const { container } = renderPhonePage(
      {
        run_history_retention: {
          state: "configured",
          source: "space",
          effective_days: 90,
          contributors: { space: { days: 90 }, flow: null }
        }
      },
      ["flows_view", "flows_run", "retention_manage"]
    );
    const settings = await screen.findByRole("region", { name: "Inställningar" });
    fireEvent.click(within(settings).getByRole("button", { name: "Inställningar" }));
    const section = within(settings).getByRole("region", { name: "Gallring" });
    const status = within(section).getByText(
      "Körningar kan tas bort automatiskt 90 dagar efter att de avslutades."
    );
    const change = within(section).getByRole("button", { name: "Ändra gallring" });
    // Under the status line, across the width, and before the rows.
    expect(status.compareDocumentPosition(change) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(
      change.compareDocumentPosition(within(section).getByText("Flödets gallringstid")) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(within(section).queryByText(/^Gallringen ändras av/)).toBeNull();
    await expectNoAxeViolations(container);

    fireEvent.click(change);
    const dialog = await screen.findByRole("dialog", { name: "Ändra gallring" });
    await within(dialog).findByRole("textbox", { name: "Flödets gallringstid" });
    // Stacked, the primary on top and Cancel under it.
    const actions = within(dialog)
      .getAllByRole("button")
      .map((button) => button.textContent)
      .filter((name) => name === "Spara" || name === "Avbryt");
    expect(actions).toEqual(["Spara", "Avbryt"]);
  });

  it("keeps a phone retention edit until the dialog closes when the screen grows", async () => {
    renderPhonePage(
      {
        run_history_retention: {
          state: "configured",
          source: "space",
          effective_days: 90,
          contributors: { space: { days: 90 }, flow: null }
        }
      },
      ["flows_view", "flows_run", "retention_manage"]
    );
    fireEvent.click(await screen.findByRole("button", { name: "Inställningar" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ändra gallring" }));
    const dialog = await screen.findByRole("dialog", { name: "Ändra gallring" });
    const days = await within(dialog).findByRole("textbox", { name: "Flödets gallringstid" });
    fireEvent.change(days, { target: { value: "37" } });

    act(() => setViewport("tablet-portrait"));
    expect(screen.getByRole("dialog", { name: "Ändra gallring" })).toBe(dialog);
    expect(within(dialog).getByDisplayValue("37")).toBe(days);
    fireEvent.click(within(dialog).getByRole("button", { name: "Avbryt" }));
    expect(await screen.findByRole("tab", { name: "Definition" })).toBeTruthy();
  });

  it("tells someone who may not change the retention who does, and offers no change", async () => {
    renderPhonePage({
      run_history_retention: {
        state: "configured",
        source: "space",
        effective_days: 90,
        contributors: { space: { days: 90 }, flow: null }
      }
    });
    const settings = await screen.findByRole("region", { name: "Inställningar" });
    fireEvent.click(within(settings).getByRole("button", { name: "Inställningar" }));
    const section = within(settings).getByRole("region", { name: "Gallring" });
    expect(within(section).queryByRole("button")).toBeNull();
    expect(within(section).queryByRole("link")).toBeNull();
    expect(
      within(section).getByText(/^Gallringen ändras av den som administrerar ytan/)
    ).toBeTruthy();
  });

  it.each([null, 2])(
    "opens the workspace only on request and keeps it through rotation (version %s)",
    async (version) => {
      renderPhonePage({ published_version: version });
      const open = await screen.findByRole("button", {
        name: "Öppna arbetsytan",
        description: "Du hittar flödesassistenten under Chatten och stegen under Definition."
      });
      expect(screen.queryByRole("tab")).toBeNull();
      expect(screen.queryByRole("button", { name: /Publicera|Exportera/ })).toBeNull();
      open.focus();
      fireEvent.click(open);
      expect(await screen.findByRole("tab", { name: "Definition", selected: true })).toBeTruthy();
      await waitFor(() =>
        expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }))
      );
      const chat = screen.getByRole("tab", { name: "Chatten" });
      fireEvent.click(chat);
      act(() => setViewport("phone-landscape"));
      act(() => setViewport("tablet-portrait"));
      act(() => setViewport("phone"));
      expect(screen.getByRole("tab", { name: "Chatten", selected: true })).toBe(chat);
      expect(api.PATCH).not.toHaveBeenCalled();
      const posts = api.POST.mock.calls.map(([path]) => path);
      expect(posts).not.toContain("/api/v1/flows/{id}/publish/");
      expect(posts).not.toContain("/api/v1/flows/{id}/runs/");
      expect(posts).not.toContain("/api/v1/conversations/");
      expect(router.push).not.toHaveBeenCalled();
      expect(router.replace).not.toHaveBeenCalled();
    }
  );

  it("keeps the run form mounted when turning a phone after opening the workspace", async () => {
    renderPhonePage();
    fireEvent.click(await screen.findByRole("button", { name: "Öppna arbetsytan" }));
    fireEvent.click(await screen.findByRole("button", { name: "Kör flödet" }));
    const dialog = await screen.findByRole("dialog", { name: "Kör Medborgarbrev" });
    const name = await within(dialog).findByLabelText(/^Namn i listan över körningar/);
    fireEvent.change(name, { target: { value: "Budgetmötet" } });
    act(() => setViewport("phone-landscape"));
    expect(screen.getByRole("dialog", { name: "Kör Medborgarbrev" })).toBe(dialog);
    expect(within(dialog).getByDisplayValue("Budgetmötet")).toBe(name);
  });

  it("offers no workspace to someone without edit access", async () => {
    renderPhonePage({
      permissions: flowPermissions({ can_edit: false, can_run: true, can_view_runs: true })
    });
    await screen.findByRole("heading", { level: 1, name: "Medborgarbrev" });
    expect(screen.queryByRole("button", { name: "Öppna arbetsytan" })).toBeNull();
    expect(screen.queryByText(/flödesassistenten/)).toBeNull();
  });

  it("opens the start form from the docked button", async () => {
    renderPhonePage();
    fireEvent.click(await screen.findByRole("button", { name: "Kör flödet" }));
    expect(await screen.findByRole("dialog", { name: "Kör Medborgarbrev" })).toBeTruthy();
  });

  it("is still the lean page, with its start form and what was typed in it, when the phone is turned", async () => {
    renderPhonePage();
    fireEvent.click(await screen.findByRole("button", { name: "Kör flödet" }));
    const dialog = await screen.findByRole("dialog", { name: "Kör Medborgarbrev" });
    const name = await within(dialog).findByLabelText(/^Namn i listan över körningar/);
    fireEvent.change(name, { target: { value: "Budgetmötet" } });

    // Sideways it is 844 px wide, but it is a phone still: nothing is swapped, nothing remounts.
    act(() => setViewport({ width: 844, height: 390, pointer: "coarse" }));
    expect(screen.getByRole("dialog", { name: "Kör Medborgarbrev" })).toBe(dialog);
    expect(within(dialog).getByLabelText(/^Namn i listan över körningar/)).toBe(name);
    expect((name as HTMLInputElement).value).toBe("Budgetmötet");
    // A phone's layout held either way: the page bar leads back to Flöden and "Kör flödet" stays
    // docked, so the page brings no breadcrumbs of its own.
    expect(screen.getByRole("group", { name: "Åtgärder för flödet" })).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Sökväg" })).toBeNull();
    expect(screen.getAllByRole("button", { name: "Kör flödet" })).toHaveLength(1);
    expect(screen.queryByRole("tab", { hidden: true })).toBeNull();
  });

  it('docks "Kör flödet" and has no breadcrumbs of its own, nor the space\'s flows to read for them', async () => {
    renderPhonePage();
    await screen.findByRole("heading", { level: 1, name: "Medborgarbrev" });
    expect(screen.getByRole("group", { name: "Åtgärder för flödet" })).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Sökväg" })).toBeNull();
    expect(api.GET).not.toHaveBeenCalledWith("/api/v1/flows/", expect.anything());
  });

  it("keeps the start form, and what was typed in it, when a tablet is split down to a phone's width", async () => {
    setViewport("tablet-portrait");
    const flow = makeFlow({
      published_version: 2,
      permissions: flowPermissions({ can_edit: true, can_run: true, can_view_runs: true })
    });
    const queryClient = testQueryClient();
    queryClient.setQueryData(flowKeys.flow(flow.id), flow);
    queryClient.setQueryData(["spaces", "space-1"], makeSpace({}));
    renderInApp(
      <Suspense>
        <FlowPage flowId={flow.id} />
      </Suspense>,
      { queryClient, appContext: testAppContext({ permissions: ["flows_view", "flows_run"] }) }
    );
    // Looking at the chat without starting a draft still allows the phone dock.
    await screen.findByRole("heading", { level: 1, name: "Medborgarbrev" });
    fireEvent.click(screen.getByRole("tab", { name: "Chatten" }));
    fireEvent.click(screen.getByRole("tab", { name: "Definition" }));
    fireEvent.click(screen.getByRole("button", { name: "Kör flödet" }));
    const dialog = await screen.findByRole("dialog", { name: "Kör Medborgarbrev" });
    fireEvent.change(await within(dialog).findByLabelText(/^Namn i listan över körningar/), {
      target: { value: "Budgetmötet" }
    });

    act(() => setViewport({ width: 600, height: 900, pointer: "coarse" }));
    // The lean page takes the workspace's place; the form stays, as does what was typed.
    expect(await screen.findByRole("group", { name: "Åtgärder för flödet" })).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "Kör Medborgarbrev" })).toBe(dialog);
    expect(
      (within(dialog).getByLabelText(/^Namn i listan över körningar/) as HTMLInputElement).value
    ).toBe("Budgetmötet");
    fireEvent.click(within(dialog).getByRole("button", { name: "Avbryt" }));
    const confirm = await screen.findByRole("alertdialog");
    fireEvent.click(within(confirm).getByRole("button", { name: "Stäng" }));
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("button", { name: "Kör flödet" }))
    );
  });

  it("says a flow that is not published cannot be run, and does not offer to", async () => {
    renderPhonePage({ published_version: null });
    expect(await screen.findByText("Flödet måste publiceras innan det går att köra.")).toBeTruthy();
    expect(screen.getByText("Utkast")).toBeTruthy();
    expect(screen.queryByText(/^Publicerad/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Kör flödet" })).toBeNull();
  });

  it("says in a personal space that runs are not removed automatically", async () => {
    renderPhonePage(
      {
        run_history_retention: {
          state: "configured",
          source: "flow",
          effective_days: 30,
          contributors: { space: null, flow: { days: 30 } }
        }
      },
      undefined,
      { personal: true }
    );
    const settings = await screen.findByRole("region", { name: "Inställningar" });
    fireEvent.click(within(settings).getByRole("button", { name: "Inställningar" }));
    expect(
      within(settings).getByText(
        "Körningar i en personlig yta tas inte bort automatiskt. Flödets gallringstid används bara när en administratör rensar körningar för hand."
      )
    ).toBeTruthy();
    expect(within(settings).queryByText(/Ytan har ingen gallringstid/)).toBeNull();
  });

  it("does not offer to run a flow the caller may not run", async () => {
    renderPhonePage({
      permissions: flowPermissions({ can_edit: false, can_run: false, can_view_runs: true })
    });
    await screen.findByRole("heading", { level: 1, name: "Medborgarbrev" });
    expect(screen.queryByRole("button", { name: "Kör flödet" })).toBeNull();
    await waitFor(() => expect(api.GET).toHaveBeenCalled());
  });
});
