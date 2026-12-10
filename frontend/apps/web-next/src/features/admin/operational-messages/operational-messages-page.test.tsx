// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";

// Tests run in Asia/Kolkata (UTC+05:30, src/test/time-zone.test.ts).
const organisationWide = {
  scope_type: "organisation",
  scope_id: null,
  scope_name: null,
  space_id: null,
  show_in_public: false,
  created_by: "admin@kommun.se"
};

const messages = [
  {
    id: "m-1",
    message: "Eneo startas om i kväll kl. 18.",
    severity: "warning",
    starts_at: "2026-11-20T08:00:00Z",
    ends_at: "2026-11-20T10:00:00Z",
    status: "scheduled",
    created_at: "2026-11-18T08:00:00Z",
    updated_at: "2026-11-18T08:00:00Z",
    ...organisationWide
  },
  {
    id: "m-2",
    message: "Ny version finns ute.",
    severity: "info",
    starts_at: "2026-11-18T04:00:00Z",
    ends_at: null,
    status: "active",
    created_at: "2026-11-18T04:00:00Z",
    updated_at: "2026-11-18T04:00:00Z",
    ...organisationWide
  },
  {
    id: "m-3",
    message: "Störning i inloggningen.",
    severity: "warning",
    starts_at: "2026-11-01T08:00:00Z",
    ends_at: "2026-11-01T09:00:00Z",
    status: "ended",
    created_at: "2026-11-01T08:00:00Z",
    updated_at: "2026-11-01T08:00:00Z",
    ...organisationWide
  },
  {
    id: "t-1",
    message: "Modellen svarar långsamt.",
    severity: "warning",
    starts_at: "2026-11-18T04:00:00Z",
    ends_at: null,
    status: "active",
    created_at: "2026-11-18T04:00:00Z",
    updated_at: "2026-11-18T04:00:00Z",
    scope_type: "model",
    scope_id: "model-1",
    scope_name: "GPT-5",
    space_id: null,
    show_in_public: false,
    created_by: "admin@kommun.se"
  },
  {
    id: "t-2",
    message: "Socialtjänstens assistent uppdateras.",
    severity: "info",
    starts_at: "2026-11-18T04:00:00Z",
    ends_at: null,
    status: "active",
    created_at: "2026-11-18T04:00:00Z",
    updated_at: "2026-11-18T04:00:00Z",
    scope_type: "space",
    scope_id: "space-1",
    scope_name: "Socialtjänsten",
    space_id: "space-1",
    show_in_public: true,
    created_by: null
  }
];

const models = {
  completion_models: [
    { id: "model-1", name: "gpt-5", nickname: "GPT-5" },
    { id: "model-2", name: "claude", nickname: null }
  ],
  embedding_models: [],
  transcription_models: [],
  image_models: []
};

const ok = (data: unknown) => Promise.resolve({ data, response: new Response("{}") });

const api = vi.hoisted(() => ({ GET: vi.fn(), DELETE: vi.fn(), POST: vi.fn(), PUT: vi.fn() }));
const toast = vi.hoisted(() => ({
  success: vi.fn(),
  info: vi.fn(),
  warning: vi.fn(),
  error: vi.fn()
}));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/toast", () => ({ toast }));

import { OperationalMessagesPage } from "./operational-messages-page";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-18T04:00:00Z"));
  api.GET.mockImplementation(get(messages));
});

/** The admin list, and the completion models the model target picks from. */
function get(items: unknown[]) {
  return (path: string) => (path === "/api/v1/ai-models/" ? ok(models) : ok({ items }));
}

const ORG_TABLE = "Hela organisationen (1)";
const TARGETED_TABLE = "Riktade meddelanden (2)";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.clearAllMocks();
});

function openRowMenu(name: string) {
  const trigger = screen.getByRole("button", { name: `Fler åtgärder för ${name}` });
  trigger.focus();
  // jsdom does not turn Enter into a click; Astryx opens menus on the key.
  fireEvent.keyDown(trigger, { key: "Enter" });
  return document.getElementById(trigger.getAttribute("aria-controls")!)!;
}

async function openCreate() {
  renderInApp(<OperationalMessagesPage />);
  await screen.findByRole("table", { name: ORG_TABLE });
  fireEvent.click(screen.getByRole("button", { name: "Nytt meddelande" }));
  return screen.findByRole("dialog", { name: "Nytt driftmeddelande" });
}

const dateField = (dialog: HTMLElement, label: "Start" | "Slut") =>
  within(dialog).getByRole("combobox", { name: new RegExp(`^${label}`) }) as HTMLInputElement;

function setDateTime(dialog: HTMLElement, label: "Start" | "Slut", date: string, time: string) {
  const field = dateField(dialog, label);
  fireEvent.change(field, { target: { value: date } });
  fireEvent.blur(field);
  const group = field.closest(".astryx-date-time-input")!;
  const timeField = group.querySelectorAll("input")[1]!;
  fireEvent.change(timeField, { target: { value: time } });
  fireEvent.blur(timeField);
}

describe("OperationalMessagesPage", () => {
  it("lists each message with its severity, times, end and status", async () => {
    const { container } = renderInApp(<OperationalMessagesPage />);

    const table = await screen.findByRole("table", { name: ORG_TABLE });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    const cells = (row: HTMLElement) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent);
    expect(cells(rows[0]!).slice(0, 2)).toEqual(["Eneo startas om i kväll kl. 18.", "Varning"]);
    expect(cells(rows[0]!)[4]).toBe("Schemalagt");
    expect(cells(rows[1]!)[3]).toBe("Inget slut");
    expect(cells(rows[1]!)[4]).toBe("Aktivt");
    expect(cells(rows[2]!)[4]).toBe("Avslutat");
    // Shown in the viewer's time zone.
    expect(cells(rows[1]!)[2]).toBe("18 nov. 2026 9:30");
    expect(document.querySelector('[data-tour="operational-messages"]')).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  it("offers one create button when there are no messages", async () => {
    api.GET.mockImplementation(get([]));
    renderInApp(<OperationalMessagesPage />);

    expect(await screen.findByText("Inga driftmeddelanden")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Nytt meddelande" })).toHaveLength(1);
  });

  it("starts a new message now, and requires an end until No end is on", async () => {
    const dialog = await openCreate();
    expect(dateField(dialog, "Start").value).not.toBe("");
    expect(dateField(dialog, "Slut").value).toBe("");

    fireEvent.click(within(dialog).getByRole("button", { name: "Spara" }));
    const message = within(dialog).getByRole("textbox", { name: /^Meddelande/ });
    expect(message.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(message);
    expect(within(dialog).getByText("Skriv ett meddelande.")).toBeTruthy();
    expect(
      within(dialog).getByText("Välj datum och tid för slutet, eller slå på Inget slut.")
    ).toBeTruthy();
    await expectNoAxeViolations(dialog);

    fireEvent.change(message, { target: { value: "Underhåll i kväll." } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Spara" }));
    expect(document.activeElement).toBe(dateField(dialog, "Slut"));
    expect(dateField(dialog, "Slut").getAttribute("aria-invalid")).toBe("true");
    expect(api.POST).not.toHaveBeenCalled();

    const noEnd = within(dialog).getByRole("switch", { name: /^Inget slut/ });
    fireEvent.click(noEnd);
    expect(dateField(dialog, "Slut").getAttribute("aria-disabled")).toBe("true");
    expect(
      within(dialog).queryByText("Välj datum och tid för slutet, eller slå på Inget slut.")
    ).toBeNull();

    api.POST.mockImplementation(() => ok({ ...messages[1], id: "m-4" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Spara" }));
    await waitFor(() =>
      expect(api.POST).toHaveBeenCalledWith("/api/v1/admin/operational-messages/", {
        body: {
          message: "Underhåll i kväll.",
          severity: "info",
          starts_at: "2026-11-18T04:00:00.000Z",
          ends_at: null,
          scope_type: "organisation",
          scope_id: null,
          show_in_public: false
        }
      })
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Driftmeddelandet skapades."));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Nytt driftmeddelande" })).toBeNull()
    );
  });

  it("says at the end field when the end is not after the start", async () => {
    const dialog = await openCreate();
    fireEvent.change(within(dialog).getByRole("textbox", { name: /^Meddelande/ }), {
      target: { value: "Underhåll" }
    });
    fireEvent.click(within(dialog).getByRole("radio", { name: "Varning" }));
    setDateTime(dialog, "Slut", "2026-11-17", "12:00");

    fireEvent.click(within(dialog).getByRole("button", { name: "Spara" }));

    const end = dateField(dialog, "Slut");
    expect(end.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(end);
    const error = within(dialog).getByText(
      "Slutet måste vara efter starten. Välj ett senare slut."
    );
    expect(end.getAttribute("aria-describedby")?.split(" ")).toContain(error.closest("[id]")!.id);
    expect(api.POST).not.toHaveBeenCalled();

    setDateTime(dialog, "Slut", "2026-11-18", "12:00");
    api.POST.mockImplementation(() => ok({ ...messages[0], id: "m-4" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Spara" }));
    await waitFor(() =>
      expect(api.POST).toHaveBeenCalledWith("/api/v1/admin/operational-messages/", {
        body: {
          message: "Underhåll",
          severity: "warning",
          starts_at: "2026-11-18T04:00:00.000Z",
          ends_at: "2026-11-18T06:30:00.000Z",
          scope_type: "organisation",
          scope_id: null,
          show_in_public: false
        }
      })
    );
  });

  it("edits a message without an end, keeping No end on", async () => {
    renderInApp(<OperationalMessagesPage />);
    await screen.findByRole("table", { name: ORG_TABLE });
    fireEvent.click(
      within(openRowMenu("Ny version finns ute.")).getByRole("menuitem", { name: "Redigera" })
    );
    const dialog = await screen.findByRole("dialog", { name: "Redigera driftmeddelande" });
    expect(
      (within(dialog).getByRole("textbox", { name: /^Meddelande/ }) as HTMLTextAreaElement).value
    ).toBe("Ny version finns ute.");
    expect(
      (within(dialog).getByRole("switch", { name: /^Inget slut/ }) as HTMLInputElement).checked
    ).toBe(true);

    api.PUT.mockImplementation(() => ok(messages[1]));
    fireEvent.click(within(dialog).getByRole("button", { name: "Spara" }));
    await waitFor(() =>
      expect(api.PUT).toHaveBeenCalledWith("/api/v1/admin/operational-messages/{id}/", {
        params: { path: { id: "m-2" } },
        body: {
          message: "Ny version finns ute.",
          severity: "info",
          starts_at: "2026-11-18T04:00:00.000Z",
          ends_at: null,
          scope_type: "organisation",
          scope_id: null,
          show_in_public: false
        }
      })
    );
  });

  it("deletes a message after confirming", async () => {
    api.DELETE.mockImplementation(() => ok(undefined));
    renderInApp(<OperationalMessagesPage />);
    await screen.findByRole("table", { name: ORG_TABLE });
    fireEvent.click(
      within(openRowMenu("Störning i inloggningen.")).getByRole("menuitem", { name: "Ta bort" })
    );
    const confirm = await screen.findByRole("alertdialog", { name: "Ta bort driftmeddelande?" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Ta bort" }));

    await waitFor(() =>
      expect(api.DELETE).toHaveBeenCalledWith("/api/v1/admin/operational-messages/{id}/", {
        params: { path: { id: "m-3" } }
      })
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Driftmeddelandet togs bort."));
  });

  it("splits the messages by reach, each tab naming how many show now", async () => {
    renderInApp(<OperationalMessagesPage />);
    const org = await screen.findByRole("tab", { name: ORG_TABLE });
    expect(org.getAttribute("aria-selected")).toBe("true");
    expect(within(screen.getByRole("table", { name: ORG_TABLE })).getAllByRole("row")).toHaveLength(
      4
    );

    fireEvent.click(screen.getByRole("tab", { name: TARGETED_TABLE }));
    const table = await screen.findByRole("table", { name: TARGETED_TABLE });
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((header) => header.textContent);
    expect(headers.slice(0, 3)).toEqual(["Meddelande", "Mål", "Utlagt av"]);
    const rows = within(table).getAllByRole("row").slice(1);
    const cells = (row: HTMLElement) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent);
    expect(cells(rows[0]!).slice(0, 3)).toEqual([
      "Modellen svarar långsamt.",
      "Modell: GPT-5",
      "admin@kommun.se"
    ]);
    expect(cells(rows[1]!).slice(0, 3)).toEqual([
      "Socialtjänstens assistent uppdateras.",
      "Yta: Socialtjänsten",
      "–"
    ]);
  });

  it("targets a model from the targeted tab, and requires one", async () => {
    renderInApp(<OperationalMessagesPage />);
    fireEvent.click(await screen.findByRole("tab", { name: TARGETED_TABLE }));
    await screen.findByRole("table", { name: TARGETED_TABLE });
    fireEvent.click(screen.getByRole("button", { name: "Nytt meddelande" }));
    const dialog = await screen.findByRole("dialog", { name: "Nytt driftmeddelande" });

    expect(
      (within(dialog).getByRole("radio", { name: "De som använder en modell" }) as HTMLInputElement)
        .checked
    ).toBe(true);
    // Off by default for anything but an assistant.
    expect(
      (within(dialog).getByRole("switch", { name: /^Visa i publika/ }) as HTMLInputElement).checked
    ).toBe(false);
    fireEvent.change(within(dialog).getByRole("textbox", { name: /^Meddelande/ }), {
      target: { value: "Långsamma svar." }
    });
    fireEvent.click(within(dialog).getByRole("switch", { name: /^Inget slut/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Spara" }));

    const model = within(dialog).getByRole("button", { name: /^Modell/ });
    expect(document.activeElement).toBe(model);
    expect(within(dialog).getByText("Välj en modell.")).toBeTruthy();
    expect(api.POST).not.toHaveBeenCalled();

    fireEvent.click(model);
    fireEvent.click(await screen.findByRole("option", { name: "GPT-5" }));
    api.POST.mockImplementation(() => ok(messages[3]));
    fireEvent.click(within(dialog).getByRole("button", { name: "Spara" }));
    await waitFor(() =>
      expect(api.POST).toHaveBeenCalledWith("/api/v1/admin/operational-messages/", {
        body: {
          message: "Långsamma svar.",
          severity: "info",
          starts_at: "2026-11-18T04:00:00.000Z",
          ends_at: null,
          scope_type: "model",
          scope_id: "model-1",
          show_in_public: false
        }
      })
    );
  });

  it("shows a space's target without changing it, and sends it back as it was", async () => {
    renderInApp(<OperationalMessagesPage />);
    fireEvent.click(await screen.findByRole("tab", { name: TARGETED_TABLE }));
    await screen.findByRole("table", { name: TARGETED_TABLE });
    fireEvent.click(
      within(openRowMenu("Socialtjänstens assistent uppdateras.")).getByRole("menuitem", {
        name: "Redigera"
      })
    );
    const dialog = await screen.findByRole("dialog", { name: "Redigera driftmeddelande" });

    expect(within(dialog).queryByRole("radio", { name: "Alla i organisationen" })).toBeNull();
    const target = within(dialog).getByRole("textbox", { name: /^Visas för/ }) as HTMLInputElement;
    expect(target.value).toBe("Yta: Socialtjänsten");
    expect(target.readOnly).toBe(true);
    expect(within(dialog).getByText("Utlagt från en yta. Målet kan bara ändras där.")).toBeTruthy();
    // The stored choice, not the default for its target.
    expect(
      (within(dialog).getByRole("switch", { name: /^Visa i publika/ }) as HTMLInputElement).checked
    ).toBe(true);
    await expectNoAxeViolations(dialog);

    api.PUT.mockImplementation(() => ok(messages[4]));
    fireEvent.click(within(dialog).getByRole("button", { name: "Spara" }));
    await waitFor(() =>
      expect(api.PUT).toHaveBeenCalledWith("/api/v1/admin/operational-messages/{id}/", {
        params: { path: { id: "t-2" } },
        body: expect.objectContaining({
          scope_type: "space",
          scope_id: "space-1",
          show_in_public: true
        })
      })
    );
  });
});
