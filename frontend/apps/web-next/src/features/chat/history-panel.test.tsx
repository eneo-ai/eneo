// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { browserApi } from "@/lib/api/browser";
import { recentConversationsQueryOptions } from "@/lib/api/conversations";
import type { ChatPartner } from "@/lib/chat/types";
import { expectNoAxeViolations } from "@/test/axe";
import { router } from "@/test/navigation";
import { renderInApp, testQueryClient } from "@/test/render";
import { HistoryAside, HistoryTab } from "./history-panel";
import { RenameSessionDialog } from "./session-actions";

const now = Date.now();
const day = 86_400_000;

type Row = { id: string; name: string; created_at: string; updated_at?: string };

type Recent = {
  id: string;
  name: string;
  created_at: string;
  last_activity_at: string;
  partner: { type: "assistant" | "default-assistant" | "group-chat"; id: string; name: string };
  space: { id: string; name: string; personal: boolean; organization: boolean };
};

const api = vi.hoisted(() => ({
  /** The history the backend holds, newest first, served two per page. */
  rows: [] as Row[],
  /** The latest conversations with every assistant (`/conversations/recent/`). */
  recent: [] as Recent[],
  cursors: [] as (string | undefined)[],
  /** While set, every read waits for it. */
  hold: null as Promise<void> | null,
  GET: vi.fn(),
  PATCH: vi.fn(async () => ({ data: {}, response: new Response() })),
  POST: vi.fn(async () => ({ data: {}, response: new Response() })),
  DELETE: vi.fn(async (_path: string, init: { params: { path: { session_id: string } } }) => {
    api.rows = api.rows.filter((row) => row.id !== init.params.path.session_id);
    return { data: null, response: new Response(null, { status: 204 }) };
  })
}));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));

beforeAll(() => {
  api.GET.mockImplementation(
    async (path: string, init: { params: { query: { cursor?: string } } }) => {
      if (api.hold) await api.hold;
      if (path === "/api/v1/conversations/recent/") {
        return { data: { items: api.recent }, response: new Response() };
      }
      const cursor = init.params.query.cursor;
      api.cursors.push(cursor);
      const start = cursor ? Number(cursor) : 0;
      const items = api.rows.slice(start, start + 2);
      const next = start + 2 < api.rows.length ? String(start + 2) : null;
      return {
        data: { items, total_count: api.rows.length, next_cursor: next },
        response: new Response()
      };
    }
  );
});
beforeEach(() => {
  api.rows = [
    { id: "s1", name: "Upphandlingsanalys", created_at: new Date(now).toISOString() },
    { id: "s2", name: "Protokoll KS", created_at: new Date(now - 40 * day).toISOString() }
  ];
  api.cursors.length = 0;
  api.hold = null;
  const space = { id: "space-1", name: "Upphandling", personal: false, organization: false };
  api.recent = [
    {
      id: "s9",
      name: "Avtalsgranskning",
      created_at: new Date(now).toISOString(),
      last_activity_at: new Date(now).toISOString(),
      partner: { type: "assistant", id: "assistant-2", name: "Avtalsgranskaren" },
      space
    },
    {
      id: "s1",
      name: "Upphandlingsanalys",
      created_at: new Date(now - day).toISOString(),
      last_activity_at: new Date(now - day).toISOString(),
      partner: { type: "assistant", id: "assistant-1", name: "Upphandlingsassistenten" },
      space
    }
  ];
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
});

const partner: ChatPartner = {
  type: "assistant",
  id: "assistant-1",
  name: "Upphandlingsassistenten"
};
/** One panel for the conversations, scoped to this partner or to all (decision 29). */
const HEADING = "Konversationer";

/** Opens a row's menu and returns the menu item with the given name. */
async function rowMenuItem(row: string, item: string) {
  const trigger = await screen.findByRole("button", { name: `Åtgärder för ${row}` });
  fireEvent.click(trigger);
  const menu = document.getElementById(trigger.getAttribute("aria-controls") ?? "");
  return within(menu!).getByRole("menuitem", { name: item });
}

/** The chat page's Historik tab: the list across the page (a sheet on a phone). */
function renderHistory({
  onSelect = vi.fn(),
  onDeleted = vi.fn(),
  queryClient = testQueryClient()
} = {}) {
  renderInApp(
    <section aria-label={HEADING}>
      <HistoryTab
        partner={partner}
        activeSessionId="s1"
        onSelect={onSelect}
        onDeleted={onDeleted}
      />
    </section>,
    { queryClient }
  );
  return { onSelect, onDeleted };
}

describe("HistoryTab", () => {
  it("groups conversations by date, marks the open one and selects on click", async () => {
    const { onSelect } = renderHistory();
    const aside = screen.getByRole("region", { name: HEADING });

    const today = await within(aside).findByRole("region", { name: "Idag" });
    const current = within(today).getByRole("button", { name: "Upphandlingsanalys" });
    expect(current.getAttribute("aria-current")).toBe("true");
    const older = within(aside).getByRole("region", { name: "Äldre" });
    fireEvent.click(within(older).getByRole("button", { name: "Protokoll KS" }));
    expect(onSelect).toHaveBeenCalledWith("s2");
  });

  it("keeps an old conversation under its own date when it is renamed today", async () => {
    const daysAgo = (days: number) => new Date(2026, 5, 15 - days, 12).toISOString();
    vi.useFakeTimers({ toFake: ["Date"], now: new Date(daysAgo(0)) });
    api.rows = [
      { id: "s1", name: "Ny", created_at: daysAgo(0) },
      { id: "s2", name: "Gårdagens", created_at: daysAgo(1) },
      { id: "s3", name: "Omdöpt", created_at: daysAgo(40), updated_at: daysAgo(0) }
    ];
    renderHistory();
    fireEvent.click(await screen.findByRole("button", { name: "Visa fler konversationer" }));

    await screen.findByRole("button", { name: "Omdöpt" });
    const headings = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(headings).toEqual(["Idag", "Igår", "Äldre"]);
    const older = screen.getByRole("region", { name: "Äldre" });
    expect(within(older).getByRole("button", { name: "Omdöpt" })).toBeTruthy();
  });

  it("has no close button as a tab, and one in the phone's sheet", async () => {
    renderHistory();
    expect(screen.queryByRole("button", { name: "Stäng listan med konversationer" })).toBeNull();
    cleanup();
    const onClose = vi.fn();
    renderInApp(
      <HistoryAside
        partner={partner}
        activeSessionId="s1"
        onSelect={vi.fn()}
        onDeleted={vi.fn()}
        onClose={onClose}
      />,
      { queryClient: testQueryClient() }
    );
    const sheet = await screen.findByRole("dialog", { name: HEADING });
    fireEvent.click(within(sheet).getByRole("button", { name: "Stäng listan med konversationer" }));
    expect(onClose).toHaveBeenCalled();
  });

  it("adds older conversations below and moves focus to the first one it added", async () => {
    api.rows.push(
      { id: "s3", name: "Budget 2027", created_at: new Date(now - 50 * day).toISOString() },
      { id: "s4", name: "Remissvar", created_at: new Date(now - 60 * day).toISOString() },
      { id: "s5", name: "Delegationsordning", created_at: new Date(now - 70 * day).toISOString() }
    );
    renderHistory();
    await screen.findByRole("button", { name: "Protokoll KS" });

    expect(screen.getByText("Laddade 2/5 konversationer")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Visa fler konversationer" }));
    const added = await screen.findByRole("button", { name: "Budget 2027" });
    expect(screen.getByText("Laddade 4/5 konversationer")).toBeTruthy();
    await waitFor(() => expect(document.activeElement).toBe(added));
    // The earlier conversations stay: the list grows instead of paging.
    expect(screen.getByRole("button", { name: "Upphandlingsanalys" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Visa fler konversationer" }));
    const last = await screen.findByRole("button", { name: "Delegationsordning" });
    expect(screen.getByText("Laddade 5/5 konversationer")).toBeTruthy();
    // No more pages: the button is gone, focus is on what it loaded.
    await waitFor(() => expect(document.activeElement).toBe(last));
    expect(screen.queryByRole("button", { name: "Visa fler konversationer" })).toBeNull();
    expect(api.cursors).toEqual([undefined, "2", "4"]);
  });

  it("deletes after a confirmation outside the menu, then keeps focus in the panel", async () => {
    const { onDeleted } = renderHistory();
    fireEvent.click(await rowMenuItem("Protokoll KS", "Ta bort"));

    const dialog = await screen.findByRole("alertdialog", { name: "Ta bort konversationen" });
    expect(within(dialog).getByText("Protokoll KS")).toBeTruthy();
    // The dialog is not part of the row's menu (Escape and focus belong to it).
    expect(dialog.closest('[role="menu"]')).toBeNull();

    fireEvent.click(within(dialog).getByRole("button", { name: "Bekräfta borttagning" }));
    await waitFor(() => expect(onDeleted).toHaveBeenCalledWith("s2"));
    expect(screen.queryByRole("button", { name: "Protokoll KS" })).toBeNull();
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { name: HEADING }))
    );
  });

  it("refreshes the recent list (Senaste, ⌘K) after renaming or deleting", async () => {
    const queryClient = testQueryClient();
    const recent = recentConversationsQueryOptions(browserApi).queryKey;
    queryClient.setQueryData(recent, []);
    const { onDeleted } = renderHistory({ queryClient });

    fireEvent.click(await rowMenuItem("Upphandlingsanalys", "Byt namn"));
    const input = await screen.findByLabelText(/^Namn/);
    fireEvent.change(input, { target: { value: "Direktupphandling" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(queryClient.getQueryState(recent)?.isInvalidated).toBe(true));
    // The history is read again once, not once per list invalidated.
    await waitFor(() => expect(queryClient.isFetching()).toBe(0));
    expect(api.cursors).toEqual([undefined, undefined]);

    queryClient.setQueryData(recent, []);
    fireEvent.click(await rowMenuItem("Protokoll KS", "Ta bort"));
    const dialog = await screen.findByRole("alertdialog", { name: "Ta bort konversationen" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Bekräfta borttagning" }));
    await waitFor(() => expect(onDeleted).toHaveBeenCalledWith("s2"));
    expect(queryClient.getQueryState(recent)?.isInvalidated).toBe(true);
  });

  it("shows a rename at once in the history and in Senaste, before either is read again", async () => {
    const queryClient = testQueryClient();
    const nav = recentConversationsQueryOptions(browserApi).queryKey;
    queryClient.setQueryData(nav, api.recent);
    renderHistory({ queryClient });
    fireEvent.click(await rowMenuItem("Upphandlingsanalys", "Byt namn"));
    const input = await screen.findByLabelText(/^Namn/);
    api.hold = new Promise(() => {});
    fireEvent.change(input, { target: { value: "Direktupphandling" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(await screen.findByRole("button", { name: "Direktupphandling" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Upphandlingsanalys" })).toBeNull();
    expect(queryClient.getQueryData<Recent[]>(nav)?.map((row) => [row.id, row.name])).toEqual([
      ["s9", "Avtalsgranskning"],
      ["s1", "Direktupphandling"]
    ]);
    // The refetch still follows.
    expect(queryClient.getQueryState(nav)?.isInvalidated).toBe(true);
  });

  it("changes no list when a rename fails", async () => {
    const queryClient = testQueryClient();
    const nav = recentConversationsQueryOptions(browserApi).queryKey;
    queryClient.setQueryData(nav, api.recent);
    renderHistory({ queryClient });
    fireEvent.click(await rowMenuItem("Upphandlingsanalys", "Byt namn"));
    const input = await screen.findByLabelText(/^Namn/);
    api.PATCH.mockResolvedValueOnce({
      error: { message: "Unavailable" },
      response: new Response(null, { status: 503 })
    } as never);
    fireEvent.change(input, { target: { value: "Direktupphandling" } });
    fireEvent.keyDown(input, { key: "Enter" });

    await waitFor(() => expect(api.PATCH).toHaveBeenCalledOnce());
    await waitFor(() => expect(screen.getByLabelText(/^Namn/)).toBeTruthy());
    expect(screen.getByRole("button", { name: "Upphandlingsanalys" })).toBeTruthy();
    expect(queryClient.getQueryData<Recent[]>(nav)).toEqual(api.recent);
  });

  it("renames and deletes from a row's menu; answers are rated in the conversation", async () => {
    renderHistory();
    const trigger = await screen.findByRole("button", { name: "Åtgärder för Upphandlingsanalys" });
    fireEvent.click(trigger);
    const menu = document.getElementById(trigger.getAttribute("aria-controls") ?? "")!;
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent)
    ).toEqual(["Byt namn", "Ta bort"]);
  });

  it("filters the loaded conversations by title and keeps older pages reachable", async () => {
    api.rows.push({ id: "s3", name: "Budget 2027", created_at: new Date(now).toISOString() });
    renderHistory();
    await screen.findByRole("button", { name: "Protokoll KS" });

    const search = screen.getByRole("textbox", { name: "Sök konversation" });
    fireEvent.change(search, { target: { value: "PROTO" } });
    expect(screen.getByRole("button", { name: "Protokoll KS" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Upphandlingsanalys" })).toBeNull();
    // The search covers what is loaded; the next page is still one click away.
    expect(screen.getByRole("button", { name: "Visa fler konversationer" })).toBeTruthy();

    fireEvent.change(search, { target: { value: "budget" } });
    expect(screen.getByText('Inga konversationer matchar "budget".')).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Visa fler konversationer" }));
    expect(await screen.findByRole("button", { name: "Budget 2027" })).toBeTruthy();

    fireEvent.change(search, { target: { value: "" } });
    expect(screen.getByRole("button", { name: "Upphandlingsanalys" })).toBeTruthy();
  });

  it("says whose conversations are missing, without a search field", async () => {
    api.rows = [];
    renderHistory();
    expect(
      await screen.findByText(
        "Inga konversationer med Upphandlingsassistenten ännu. Din första fråga hamnar här."
      )
    ).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "Sök konversation" })).toBeNull();
  });

  it("names the personal assistant's list after the personal assistant", async () => {
    api.rows = [];
    renderInApp(
      <HistoryTab
        partner={{ type: "default-assistant", id: "d", name: "Default", personalSpace: true }}
        activeSessionId={null}
        onSelect={vi.fn()}
        onDeleted={vi.fn()}
      />,
      { queryClient: testQueryClient() }
    );
    expect(
      await screen.findByText(
        "Inga konversationer med Personlig assistent ännu. Din första fråga hamnar här."
      )
    ).toBeTruthy();
    expect(screen.queryByText(/Default/)).toBeNull();
  });

  it("names untitled conversations", async () => {
    api.rows[1]!.name = "";
    renderHistory();
    expect(await screen.findByRole("button", { name: "Namnlös" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Åtgärder för Namnlös" })).toBeTruthy();
    fireEvent.click(await rowMenuItem("Namnlös", "Ta bort"));
    const dialog = await screen.findByRole("alertdialog", { name: "Ta bort konversationen" });
    expect(within(dialog).getByText("Namnlös")).toBeTruthy();
  });

  it("has no axe violations", async () => {
    renderHistory();
    await screen.findByRole("region", { name: "Idag" });
    await expectNoAxeViolations(document.body);
  });
});

describe("HistoryAside scope (decision 29)", () => {
  const scope = () => screen.getByRole("radiogroup", { name: "Visa konversationer" });

  it("lists this assistant's conversations, and under Alla everyone's with whom they are with", async () => {
    renderHistory();
    expect(
      within(scope())
        .getByRole("radio", { name: "Den här assistenten" })
        .getAttribute("aria-checked")
    ).toBe("true");
    await screen.findByRole("button", { name: "Protokoll KS" });

    fireEvent.click(within(scope()).getByRole("radio", { name: "Alla" }));
    const other = await screen.findByRole("button", { name: /^Avtalsgranskning/ });
    expect(other.textContent).toContain("Avtalsgranskaren i Upphandling");
    expect(screen.queryByRole("button", { name: "Protokoll KS" })).toBeNull();
    expect(
      screen.getByRole("button", { name: /^Upphandlingsanalys/ }).getAttribute("aria-current")
    ).toBe("true");
    // The latest conversations, not a paged list.
    expect(screen.queryByRole("button", { name: "Visa fler konversationer" })).toBeNull();
    await expectNoAxeViolations(document.body);
  });

  it("opens a conversation with another assistant where it lives, one with this assistant here", async () => {
    const { onSelect } = renderHistory();
    fireEvent.click(within(scope()).getByRole("radio", { name: "Alla" }));

    fireEvent.click(await screen.findByRole("button", { name: /^Avtalsgranskning/ }));
    expect(router.push).toHaveBeenCalledWith(
      "/spaces/space-1/chat?type=assistant&id=assistant-2&session_id=s9"
    );
    expect(onSelect).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /^Upphandlingsanalys/ }));
    expect(onSelect).toHaveBeenCalledWith("s1");
  });

  it("drops a deleted conversation from Alla at once and refreshes both lists", async () => {
    const queryClient = testQueryClient();
    // The SideNav's "Senaste" holds it too.
    const nav = recentConversationsQueryOptions(browserApi).queryKey;
    queryClient.setQueryData(nav, api.recent);
    // …and so does the history of the assistant it is with.
    const theirs = ["conversations", "assistant", "assistant-2"];
    queryClient.setQueryData(theirs, {
      pages: [{ items: [{ id: "s9", name: "Avtalsgranskning" }], next_cursor: null }],
      pageParams: [null]
    });
    const { onDeleted } = renderHistory({ queryClient });
    fireEvent.click(within(scope()).getByRole("radio", { name: "Alla" }));
    fireEvent.click(await rowMenuItem("Avtalsgranskning", "Ta bort"));
    const dialog = await screen.findByRole("alertdialog", { name: "Ta bort konversationen" });
    api.recent = api.recent.filter((row) => row.id !== "s9");
    fireEvent.click(within(dialog).getByRole("button", { name: "Bekräfta borttagning" }));

    await waitFor(() => expect(onDeleted).toHaveBeenCalledWith("s9"));
    expect(screen.queryByRole("button", { name: /^Avtalsgranskning/ })).toBeNull();
    expect(queryClient.getQueryData<{ id: string }[]>(nav)?.map((row) => row.id)).toEqual(["s1"]);
    expect(queryClient.getQueryState(nav)?.isInvalidated).toBe(true);
    expect(
      queryClient.getQueryData<{ pages: { items: unknown[] }[] }>(theirs)?.pages[0]?.items
    ).toEqual([]);
    expect(queryClient.getQueryState(theirs)?.isInvalidated).toBe(true);
  });

  it("renames under Alla at once in every list, a later history page included", async () => {
    const queryClient = testQueryClient();
    const nav = recentConversationsQueryOptions(browserApi).queryKey;
    queryClient.setQueryData(nav, api.recent);
    // The other assistant's history has it on its second loaded page.
    const theirs = ["conversations", "assistant", "assistant-2"];
    queryClient.setQueryData(theirs, {
      pages: [
        { items: [{ id: "s8", name: "Remiss" }], next_cursor: "1" },
        { items: [{ id: "s9", name: "Avtalsgranskning" }], next_cursor: null }
      ],
      pageParams: [null, "1"]
    });
    renderHistory({ queryClient });
    fireEvent.click(within(scope()).getByRole("radio", { name: "Alla" }));
    fireEvent.click(await rowMenuItem("Avtalsgranskning", "Byt namn"));
    const input = await screen.findByLabelText(/^Namn/);
    api.hold = new Promise(() => {});
    fireEvent.change(input, { target: { value: "Ramavtal" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(await screen.findByRole("button", { name: /^Ramavtal/ })).toBeTruthy();
    expect(queryClient.getQueryData<Recent[]>(nav)?.map((row) => row.name)).toEqual([
      "Ramavtal",
      "Upphandlingsanalys"
    ]);
    expect(
      queryClient
        .getQueryData<{ pages: { items: { name: string }[] }[] }>(theirs)
        ?.pages.map((page) => page.items.map((item) => item.name))
    ).toEqual([["Remiss"], ["Ramavtal"]]);
    expect(queryClient.getQueryState(nav)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(theirs)?.isInvalidated).toBe(true);
  });

  it("scopes a group chat's list to the group chat", async () => {
    renderInApp(
      <HistoryTab
        partner={{ type: "group-chat", id: "g1", name: "Ledningsgruppen" }}
        activeSessionId={null}
        onSelect={vi.fn()}
        onDeleted={vi.fn()}
      />,
      { queryClient: testQueryClient() }
    );
    expect(within(scope()).getByRole("radio", { name: "Den här gruppchatten" })).toBeTruthy();
  });
});

describe("RenameSessionDialog", () => {
  it("renames with a visible label and saves on Enter", () => {
    const onSave = vi.fn();
    const session = { id: "s1", name: "Gammalt namn" };
    const { rerender } = renderInApp(
      <RenameSessionDialog session={session} pending={false} onCancel={vi.fn()} onSave={onSave} />
    );
    const input = screen.getByLabelText(/^Namn/);
    fireEvent.change(input, { target: { value: "Nytt namn" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSave).toHaveBeenCalledWith("Nytt namn");

    rerender(<RenameSessionDialog session={session} pending onCancel={vi.fn()} onSave={onSave} />);
    expect((screen.getByLabelText(/^Namn/) as HTMLInputElement).value).toBe("Nytt namn");
  });

  it("shows an empty name at the field on save, which takes focus", async () => {
    const onSave = vi.fn();
    renderInApp(
      <RenameSessionDialog
        session={{ id: "s1", name: "Gammalt namn" }}
        pending={false}
        onCancel={vi.fn()}
        onSave={onSave}
      />
    );
    const dialog = screen.getByRole("dialog", { name: "Byt namn" });
    // Required is the default and unmarked (decision 40).
    const input = within(dialog).getByRole("textbox", { name: "Namn" });
    expect(input.getAttribute("aria-required")).toBe("true");
    const save = within(dialog).getByRole("button", { name: "Spara" }) as HTMLButtonElement;
    fireEvent.change(input, { target: { value: "  " } });
    // Never disabled: a disabled button says nothing about what is missing.
    expect(save.disabled).toBe(false);

    fireEvent.click(save);

    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(within(dialog).getByText("Detta fält är obligatoriskt")).toBeTruthy();
    expect(document.activeElement).toBe(input);
    expect(onSave).not.toHaveBeenCalled();
    await expectNoAxeViolations(dialog);
  });

  it("discards an unsaved name and validation when the same dialog reopens", () => {
    const session = { id: "s1", name: "Gammalt namn" };
    const onCancel = vi.fn();
    const onSave = vi.fn();
    const dialog = (current: typeof session | null) => (
      <RenameSessionDialog session={current} pending={false} onCancel={onCancel} onSave={onSave} />
    );
    const { rerender } = renderInApp(dialog(session));

    fireEvent.change(screen.getByLabelText(/^Namn/), { target: { value: "Osparat namn" } });
    fireEvent.click(screen.getByRole("button", { name: "Avbryt" }));
    rerender(dialog(null));
    rerender(dialog(session));
    expect((screen.getByLabelText(/^Namn/) as HTMLInputElement).value).toBe("Gammalt namn");

    const input = screen.getByLabelText(/^Namn/);
    fireEvent.change(input, { target: { value: "  " } });
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));
    expect(input.getAttribute("aria-invalid")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Avbryt" }));
    rerender(dialog(null));
    rerender(dialog(session));

    const reopened = screen.getByLabelText(/^Namn/) as HTMLInputElement;
    expect(reopened.value).toBe("Gammalt namn");
    expect(reopened.getAttribute("aria-invalid")).not.toBe("true");
    expect(screen.queryByText("Detta fält är obligatoriskt")).toBeNull();
    expect(onSave).not.toHaveBeenCalled();
  });
});
