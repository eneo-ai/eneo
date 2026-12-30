// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EneoApiError } from "@/lib/api/errors";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp, testAppContext } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { replaceUrl } from "@/test/navigation";

const api = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn(), DELETE: vi.fn() }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
const searchParams = vi.hoisted(() => ({ value: "role_id=custom" }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("./user-editor", () => ({
  // Stands in for the editor: a dialog named after the user it edits.
  UserEditorDialog: ({ open, user }: { open: boolean; user?: { email: string } }) =>
    open && user ? <div role="dialog" aria-label={`Redigera ${user.email}`} /> : null,
  IssuedPasswordDialog: () => null
}));

import { AdminUsersPage } from "./users-page";

/** The signed-in admin: not a user in the lists below. */
const appContext = testAppContext({ user: { id: "me" } });

const ok = (data: unknown) =>
  Promise.resolve({ data, response: new Response("{}", { status: 200 }) });

const user = (overrides: Record<string, unknown>) => ({
  id: "u1",
  email: "anna.lind@kommun.se",
  username: "anna.lind",
  used_tokens: 0,
  email_verified: true,
  quota_limit: null,
  is_active: true,
  state: "active",
  roles: [{ id: "custom", name: "Manager", permissions: [] }],
  user_groups: [],
  ...overrides
});

const users = [
  user({}),
  user({
    id: "u2",
    email: "per.berg@kommun.se",
    username: null,
    state: "invited",
    roles: []
  })
];

type Page = {
  items: unknown[];
  totalPages?: number;
  page?: number;
  pageSize?: number;
  totalCount?: number;
  active?: number;
};

/** Answers the users endpoint with `pages(query)`, the roles endpoint with one role. */
function serve(pages: (query: Record<string, unknown>) => Page) {
  api.GET.mockImplementation(
    (path: string, init?: { params?: { query?: Record<string, unknown> } }) => {
      if (path === "/api/v1/roles/") {
        return ok({
          roles: { items: [{ id: "custom", name: "Manager", permissions: [] }] },
          predefined_roles: { items: [] }
        });
      }
      if (path === "/api/v1/admin/password-policy") {
        return ok({ max_age_days: null });
      }
      const query = init?.params?.query ?? {};
      const {
        items,
        totalPages = 1,
        page = Number(query.page),
        pageSize = 100,
        totalCount = items.length,
        active = 1
      } = pages(query);
      return ok({
        items,
        metadata: {
          page,
          page_size: pageSize,
          total_pages: totalPages,
          total_count: totalCount,
          counts: { active, inactive: 3 },
          has_next: page < totalPages,
          has_previous: page > 1
        }
      });
    }
  );
}

function renderUsers() {
  return renderInApp(<AdminUsersPage />, {
    appContext,
    route: `/admin/users${searchParams.value ? `?${searchParams.value}` : ""}`
  });
}

function renderPage(items: unknown[] = []) {
  serve(() => ({ items }));
  return renderUsers();
}

function usersQuery(overrides: Record<string, unknown>) {
  return {
    params: {
      query: {
        page: 1,
        page_size: 100,
        search_email: undefined,
        search_name: undefined,
        state_filter: "active",
        role_id: undefined,
        ...overrides
      }
    }
  };
}

function liveRegion() {
  return document.querySelector("[data-astryx-live-region='polite']")?.textContent ?? "";
}

/** Lets a frame pass: Astryx writes an announcement into its region in the next frame. */
function nextFrame() {
  return act(
    () => new Promise<void>((resolve) => requestAnimationFrame(() => setTimeout(resolve)))
  );
}

afterEach(() => {
  cleanup();
  // Astryx keeps one live region on <body> (re-created on the next announce):
  // no announcement may carry over into the next test.
  document.querySelectorAll("[data-astryx-live-region]").forEach((region) => region.remove());
  vi.clearAllMocks();
  searchParams.value = "role_id=custom";
});

describe("AdminUsersPage", () => {
  it("follows external filters and discards pending search drafts", async () => {
    serve(() => ({ items: users, totalPages: 8 }));
    renderUsers();
    await screen.findByText("anna.lind@kommun.se");
    const email = screen.getByRole("textbox", { name: "E-post" });
    const username = screen.getByRole("textbox", { name: "Användarnamn" });
    vi.useFakeTimers();
    try {
      fireEvent.change(email, { target: { value: "old-draft" } });
      fireEvent.change(username, { target: { value: "other-draft" } });
      act(() => replaceUrl("/admin/users?tab=inactive&search=restored&search_name=anna&page=3"));
      expect(email).toHaveProperty("value", "restored");
      expect(username).toHaveProperty("value", "anna");
      act(() => vi.advanceTimersByTime(300));
      expect(window.location.search).toBe("?tab=inactive&search=restored&search_name=anna&page=3");
      expect(api.GET).toHaveBeenCalledWith(
        "/api/v1/admin/users/",
        usersQuery({
          page: 3,
          state_filter: "inactive",
          search_email: "restored",
          search_name: "anna"
        })
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("filters users by the role a link names and can return to all users", async () => {
    renderPage();
    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith(
        "/api/v1/admin/users/",
        usersQuery({ role_id: "custom" })
      )
    );
    expect(await screen.findByRole("combobox", { name: "Roll" })).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Roll" }).textContent).toContain("Manager")
    );
    fireEvent.click(screen.getByRole("button", { name: "Rensa filter" }));
    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith("/api/v1/admin/users/", usersQuery({}))
    );
    expect(screen.getByRole("combobox", { name: "Roll" }).textContent).toContain("Alla roller");
  });

  it("filters by a role chosen from the dropdown", async () => {
    searchParams.value = "";
    renderPage(users);
    await screen.findByText("anna.lind@kommun.se");

    fireEvent.click(screen.getByRole("combobox", { name: "Roll" }));
    fireEvent.click(await screen.findByRole("option", { name: "Manager" }));

    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith(
        "/api/v1/admin/users/",
        usersQuery({ role_id: "custom" })
      )
    );
  });

  it("searches by username and e-mail together, from three characters, and clears both", async () => {
    searchParams.value = "";
    renderPage(users);
    await screen.findByText("anna.lind@kommun.se");
    const email = screen.getByRole("textbox", { name: "E-post" });
    const username = screen.getByRole("textbox", { name: "Användarnamn" });
    // Both say what the search needs (at least three characters).
    expect(email.getAttribute("aria-describedby")).toContain(
      username.getAttribute("aria-describedby")!.split(" ").at(-1)!
    );

    fireEvent.change(username, { target: { value: "an" } });
    fireEvent.change(email, { target: { value: "kommun" } });
    await waitFor(
      () =>
        expect(api.GET).toHaveBeenCalledWith(
          "/api/v1/admin/users/",
          usersQuery({ search_email: "kommun" })
        ),
      { timeout: 2000 }
    );
    // Two characters are not sent (the backend rejects them).
    expect(api.GET).not.toHaveBeenCalledWith(
      "/api/v1/admin/users/",
      usersQuery({ search_email: "kommun", search_name: "an" })
    );

    fireEvent.change(username, { target: { value: "anna" } });
    await waitFor(
      () =>
        expect(api.GET).toHaveBeenCalledWith(
          "/api/v1/admin/users/",
          usersQuery({ search_email: "kommun", search_name: "anna" })
        ),
      { timeout: 2000 }
    );
    expect(window.location.search).toBe("?search=kommun&search_name=anna");

    api.GET.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "Rensa filter" }));
    expect((email as HTMLInputElement).value).toBe("");
    expect((username as HTMLInputElement).value).toBe("");
    // The unfiltered list is cached from the first load.
    await waitFor(() => expect(window.location.search).toBe(""));
    // Once the old drafts' debounce runs out, the cleared search stays cleared.
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(window.location.search).toBe("");
    expect(api.GET).not.toHaveBeenCalledWith("/api/v1/admin/users/", expect.anything());
  });

  it("offers to clear the filters only while one is set, and keeps focus on the list", async () => {
    searchParams.value = "";
    renderPage(users);
    await screen.findByText("anna.lind@kommun.se");
    // Nothing to clear on an unfiltered list.
    expect(screen.queryByRole("button", { name: "Rensa filter" })).toBeNull();

    fireEvent.change(screen.getByRole("textbox", { name: "E-post" }), {
      target: { value: "an" }
    });
    const clear = screen.getByRole("button", { name: "Rensa filter" });
    act(() => clear.focus());
    fireEvent.click(clear);

    expect(screen.queryByRole("button", { name: "Rensa filter" })).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("tabpanel")));
  });

  it("shows each user's groups", async () => {
    searchParams.value = "";
    renderPage([
      user({
        user_groups: [
          { id: "g1", name: "Ekonomi" },
          { id: "g2", name: "Arkiv" }
        ]
      }),
      user({ id: "u2", email: "per.berg@kommun.se", user_groups: [] })
    ]);
    const table = await screen.findByRole("table", { name: "Aktiva användare" });
    expect(within(table).getByRole("columnheader", { name: "Användargrupper" })).toBeTruthy();
    const [, anna, per] = within(table).getAllByRole("row");
    expect(within(anna!).getByTitle("Ekonomi")).toBeTruthy();
    expect(within(anna!).getByTitle("Arkiv")).toBeTruthy();
    expect(within(per!).getAllByText("Ingen").length).toBeGreaterThan(0);
  });

  it("tells the admin to filter when the list runs past the page cap", async () => {
    searchParams.value = "";
    serve(() => ({ items: users, totalPages: 100, totalCount: 10_500 }));
    renderUsers();
    expect(await screen.findByText(/Listan visar högst 100 sidor/)).toBeTruthy();
  });

  it("lists users with avatar, roles, status and a named row menu", async () => {
    searchParams.value = "";
    renderPage(users);

    const table = await screen.findByRole("table", { name: "Aktiva användare" });
    const [, anna, per] = within(table).getAllByRole("row");
    expect(within(anna!).getByText("anna.lind")).toBeTruthy();
    expect(within(anna!).getByText("anna.lind@kommun.se")).toBeTruthy();
    expect(within(anna!).getByTitle("Manager")).toBeTruthy();
    expect(within(anna!).getByText("Aktiv")).toBeTruthy();
    expect(
      within(anna!).getByRole("button", { name: "Fler åtgärder för anna.lind@kommun.se" })
    ).toBeTruthy();
    // Without a username the email is the name.
    expect(within(per!).getByText("per.berg@kommun.se")).toBeTruthy();
    expect(within(per!).getAllByText("Inbjuden")).toHaveLength(1);

    expect(screen.getByRole("heading", { level: 1, name: "Användare" })).toBeTruthy();
    // No breadcrumb above the title: the admin navigation says where this is.
    expect(screen.queryByText("Organisation")).toBeNull();
    expect(screen.getByRole("textbox", { name: "E-post" })).toBeTruthy();
    expect(screen.queryByText(/Listan visar högst 100 sidor/)).toBeNull();
    expect(screen.getByText("2 användare")).toBeTruthy();
    await expectNoAxeViolations(document.body);
  });

  it("holds each user's name in view where the table scrolls sideways (decision 9)", async () => {
    searchParams.value = "";
    renderPage(users);
    const table = await screen.findByRole("table", { name: "Aktiva användare" });
    // Every column stays; the name is pinned, so a phone scrolls the rest.
    const pinned = within(table)
      .getAllByRole("columnheader")
      .filter((cell) => cell.style.insetInlineStart);
    expect(pinned.map((cell) => cell.textContent)).toEqual(["Användare"]);
    expect(within(table).getAllByRole("columnheader")).toHaveLength(5);
    // An iPad held upright leaves it 682 px beside the icon rail: it fits whole.
    expect(Number.parseFloat(table.style.minWidth)).toBeLessThanOrEqual(682);
    // Its scroll region is named after the table.
    expect(screen.getByRole("group", { name: "Aktiva användare" })).toBeTruthy();
  });

  it("switches between active and inactive users with the tabs", async () => {
    searchParams.value = "";
    renderPage(users);
    const inactive = await screen.findByRole("tab", { name: "Inaktiva 3" });
    expect(screen.getByRole("tab", { name: "Aktiva 1" }).getAttribute("aria-selected")).toBe(
      "true"
    );

    fireEvent.click(inactive);

    expect(inactive.getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("tabpanel").getAttribute("aria-labelledby")).toBe(inactive.id);
    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith(
        "/api/v1/admin/users/",
        usersQuery({ state_filter: "inactive" })
      )
    );
  });

  it("announces the result count of a search once its results are in", async () => {
    searchParams.value = "";
    serve((query) => ({ items: query.search_email ? [users[0]] : users }));
    renderUsers();
    await screen.findByText("2 användare");
    // Not on first load. Astryx's spinner may still say "Läser in" there.
    await nextFrame();
    expect(liveRegion()).not.toContain("användare");

    fireEvent.change(screen.getByRole("textbox", { name: "E-post" }), {
      target: { value: "anna" }
    });

    await waitFor(() => expect(liveRegion()).toBe("1 användare"), { timeout: 2000 });
    expect(screen.getByText("1 användare", { selector: "p" })).toBeTruthy();
  });
});

describe("AdminUsersPage on a phone", () => {
  beforeEach(() => {
    searchParams.value = "";
    setViewport("phone");
  });

  it("shows one e-mail search and the users as rows, the first screen not filled by filters", async () => {
    renderPage(users);
    const list = await screen.findByRole("list", { name: "Aktiva användare" });
    expect(screen.queryByRole("table")).toBeNull();
    // The username and role filters wait behind the Filter button.
    expect(within(screen.getByRole("search")).getAllByRole("textbox")).toEqual([
      screen.getByRole("textbox", { name: "Sök på e-post" })
    ]);
    // The rule for this field only; the username's waits in the sheet.
    const hint = screen
      .getByRole("textbox", { name: "Sök på e-post" })
      .getAttribute("aria-describedby")!;
    expect(document.getElementById(hint)?.textContent).toBe("Ange minst 3 tecken.");
    expect(screen.queryByRole("combobox", { name: "Roll" })).toBeNull();
    expect(screen.getByRole("button", { name: "Filter" })).toBeTruthy();
    expect(screen.getByText("2 användare")).toBeTruthy();

    const [anna, per] = within(list).getAllByRole("listitem");
    expect(within(anna!).getByText("anna.lind")).toBeTruthy();
    expect(within(anna!).getByText("anna.lind@kommun.se")).toBeTruthy();
    expect(within(anna!).getByText("Roll: Manager")).toBeTruthy();
    expect(
      within(anna!).getByRole("button", { name: "Fler åtgärder för anna.lind@kommun.se" })
    ).toBeTruthy();
    // Without a username the e-mail is the name, once.
    expect(within(per!).getAllByText("per.berg@kommun.se")).toHaveLength(1);
    expect(within(per!).getByText("Inbjuden")).toBeTruthy();
    await expectNoAxeViolations(document.body);
  });

  it("filters by username and role in the Filter sheet", async () => {
    renderPage(users);
    await screen.findByRole("list", { name: "Aktiva användare" });

    fireEvent.click(screen.getByRole("button", { name: "Filter" }));
    const sheet = await screen.findByRole("dialog", { name: "Filter" });
    fireEvent.change(within(sheet).getByRole("textbox", { name: "Användarnamn" }), {
      target: { value: "anna" }
    });
    await waitFor(
      () =>
        expect(api.GET).toHaveBeenCalledWith(
          "/api/v1/admin/users/",
          usersQuery({ search_name: "anna" })
        ),
      { timeout: 2000 }
    );
    expect(await screen.findByRole("button", { name: "Filter (1)" })).toBeTruthy();

    fireEvent.click(within(sheet).getByRole("combobox", { name: "Roll" }));
    fireEvent.click(await screen.findByRole("option", { name: "Manager" }));
    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith(
        "/api/v1/admin/users/",
        usersQuery({ search_name: "anna", role_id: "custom" })
      )
    );
    expect(await screen.findByRole("button", { name: "Filter (2)" })).toBeTruthy();
    await expectNoAxeViolations(document.body);

    fireEvent.click(within(sheet).getByRole("button", { name: "Klar" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Filter" })).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Rensa filter" }));
    expect(await screen.findByRole("button", { name: "Filter" })).toBeTruthy();
  });

  it("keeps a typed search and an open editor through a turn across 768 px", async () => {
    renderPage(users);
    const list = await screen.findByRole("list", { name: "Aktiva användare" });
    fireEvent.change(screen.getByRole("textbox", { name: "Sök på e-post" }), {
      target: { value: "ann" }
    });
    const trigger = within(list).getByRole("button", {
      name: "Fler åtgärder för anna.lind@kommun.se"
    });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "Enter" });
    const menu = document.getElementById(trigger.getAttribute("aria-controls")!)!;
    fireEvent.click(within(menu).getByRole("menuitem", { name: "Redigera användare" }));
    expect(screen.getByRole("dialog", { name: "Redigera anna.lind@kommun.se" })).toBeTruthy();

    act(() => setViewport("desktop"));

    expect(await screen.findByRole("table", { name: "Aktiva användare" })).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "Redigera anna.lind@kommun.se" })).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "E-post" })).toHaveProperty("value", "ann");
  });

  it("keeps the e-mail search focused, with what was typed, through a turn across 768 px and back", async () => {
    renderPage(users);
    await screen.findByRole("list", { name: "Aktiva användare" });
    const phoneField = screen.getByRole("textbox", { name: "Sök på e-post" });
    phoneField.focus();
    fireEvent.change(phoneField, { target: { value: "ann" } });

    // The phone held sideways: 844 px wide.
    act(() => setViewport({ width: 844, height: 390, pointer: "coarse" }));
    await screen.findByRole("table", { name: "Aktiva användare" });
    const wideField = screen.getByRole("textbox", { name: "E-post" });
    expect(wideField).toHaveProperty("value", "ann");
    expect(document.activeElement).toBe(wideField);

    act(() => setViewport("phone"));
    await screen.findByRole("list", { name: "Aktiva användare" });
    const backField = screen.getByRole("textbox", { name: "Sök på e-post" });
    expect(backField).toHaveProperty("value", "ann");
    expect(document.activeElement).toBe(backField);
  });

  it("does not reopen the Filter sheet on its own after a turn to 768 px and back", async () => {
    renderPage(users);
    await screen.findByRole("list", { name: "Aktiva användare" });
    fireEvent.click(screen.getByRole("button", { name: "Filter" }));
    expect(await screen.findByRole("dialog", { name: "Filter" })).toBeTruthy();

    act(() => setViewport("desktop"));
    await screen.findByRole("table", { name: "Aktiva användare" });
    act(() => setViewport("phone"));

    await screen.findByRole("list", { name: "Aktiva användare" });
    expect(screen.queryByRole("dialog", { name: "Filter" })).toBeNull();
    expect(screen.getByRole("button", { name: "Filter" }).getAttribute("aria-expanded")).toBe(
      "false"
    );
  });
});

describe("AdminUsersPage paging", () => {
  beforeEach(() => {
    searchParams.value = "";
  });

  it("keeps the pressed page button enabled and focused while the page loads", async () => {
    let release: () => void = () => {};
    serve((query) => ({ items: [user({ email: `sida${query.page}@kommun.se` })], totalPages: 3 }));
    renderUsers();
    await screen.findByText("sida1@kommun.se");

    // Page 2 answers only when released: the list is still loading.
    const pending = new Promise<void>((resolve) => (release = resolve));
    const serveNow = api.GET.getMockImplementation()!;
    api.GET.mockImplementation(async (path: string, init: unknown) => {
      if (path === "/api/v1/admin/users/") await pending;
      return serveNow(path, init);
    });
    const page2 = screen.getByRole("button", { name: "Gå till sida 2" });
    page2.focus();
    fireEvent.click(page2);

    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith("/api/v1/admin/users/", usersQuery({ page: 2 }))
    );
    expect(page2.hasAttribute("disabled")).toBe(false);
    expect(page2.getAttribute("aria-current")).toBe("page");
    expect(document.activeElement).toBe(page2);

    await act(async () => release());
    expect(await screen.findByText("sida2@kommun.se")).toBeTruthy();
    expect(document.activeElement).toBe(page2);
  });

  it("keeps focus on the next-page button when it disables at the last page", async () => {
    serve((query) => ({ items: [user({ email: `sida${query.page}@kommun.se` })], totalPages: 2 }));
    renderUsers();
    await screen.findByText("sida1@kommun.se");

    const next = screen.getByRole("button", { name: "Gå till nästa sida" });
    next.focus();
    fireEvent.click(next);

    expect(await screen.findByText("sida2@kommun.se")).toBeTruthy();
    // Disabled through aria-disabled, not the attribute a browser drops focus for.
    expect(next.getAttribute("aria-disabled")).toBe("true");
    expect(next.hasAttribute("disabled")).toBe(false);
    expect(document.activeElement).toBe(next);
  });

  /** The users cannot be read until `mend` is called. */
  function breakUsers() {
    const answer = api.GET.getMockImplementation()!;
    api.GET.mockImplementation((path: string, init: unknown) =>
      path === "/api/v1/admin/users/"
        ? Promise.reject(new EneoApiError("away", { status: 503 }))
        : answer(path, init)
    );
    return () => api.GET.mockImplementation(answer);
  }

  it("says that the users could not be read, not that there are none", async () => {
    serve(() => ({ items: users }));
    const mend = breakUsers();
    renderUsers();
    const retry = await screen.findByRole("button", { name: "Försök igen" });
    expect(screen.queryByText("Inga användare hittades")).toBeNull();
    mend();
    retry.focus();
    fireEvent.click(retry);
    // A second press, while the first one is on its way.
    fireEvent.keyDown(retry, { key: "Enter" });
    expect(document.activeElement).toBe(retry);
    expect(await screen.findByText("anna.lind@kommun.se")).toBeTruthy();
    // The button is gone: the keyboard is at the users it brought.
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("tabpanel")));
  });

  it("keeps the pager, and the keyboard's place, when a page cannot be read", async () => {
    serve((query) => ({ items: [user({ email: `sida${query.page}@kommun.se` })], totalPages: 2 }));
    renderUsers();
    await screen.findByText("sida1@kommun.se");
    breakUsers();
    const next = screen.getByRole("button", { name: "Gå till nästa sida" });
    next.focus();
    fireEvent.click(next);
    await screen.findByRole("button", { name: "Försök igen" });
    expect(document.activeElement).toBe(next);
    fireEvent.click(screen.getByRole("button", { name: "Gå till föregående sida" }));
    expect(await screen.findByText("sida1@kommun.se")).toBeTruthy();
  });

  it("offers no pages of another list until that list has been read", async () => {
    serve((query) => ({ items: [user({ email: `sida${query.page}@kommun.se` })], totalPages: 3 }));
    renderUsers();
    await screen.findByText("sida1@kommun.se");
    let release!: () => void;
    const pending = new Promise<void>((resolve) => (release = resolve));
    const serveNow = api.GET.getMockImplementation()!;
    api.GET.mockImplementation(async (path: string, init: unknown) => {
      if (path === "/api/v1/admin/users/") await pending;
      return serveNow(path, init);
    });
    fireEvent.click(screen.getByRole("tab", { name: /^Inaktiva/ }));
    expect(screen.getByText("sida1@kommun.se")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Gå till nästa sida" })).toBeNull();
    await act(async () => release());
    expect(await screen.findByRole("button", { name: "Gå till nästa sida" })).toBeTruthy();
  });

  it("shows the last page instead of an empty one when the page runs past the end", async () => {
    searchParams.value = "page=4";
    serve((query) =>
      Number(query.page) > 2
        ? { items: [], totalPages: 2 }
        : { items: [user({ email: `sida${query.page}@kommun.se` })], totalPages: 2 }
    );
    renderUsers();

    expect(await screen.findByText("sida2@kommun.se")).toBeTruthy();
    expect(api.GET).toHaveBeenCalledWith("/api/v1/admin/users/", usersQuery({ page: 2 }));
  });

  it("reads a page that was past the end again once there are users on it", async () => {
    let totalPages = 1;
    serve((query) => ({
      items:
        Number(query.page) > totalPages ? [] : [user({ email: `sida${query.page}@kommun.se` })],
      totalPages,
      totalCount: totalPages === 1 ? 100 : 101
    }));
    searchParams.value = "page=2";
    renderUsers();
    // Someone has joined by the time the last page is read.
    totalPages = 2;
    expect(await screen.findByText("sida1@kommun.se")).toBeTruthy();

    fireEvent.click(await screen.findByRole("button", { name: "Gå till nästa sida" }));
    expect(await screen.findByText("sida2@kommun.se")).toBeTruthy();
  });

  it("counts the users in one way, also beside a page that was read earlier", async () => {
    let total = 101;
    serve((query) => ({
      items:
        Number(query.page) > total / 100 + 1 ? [] : [user({ email: `sida${query.page}@x.se` })],
      totalPages: Math.ceil(total / 100),
      totalCount: total,
      active: total
    }));
    renderUsers();
    expect(await screen.findByText("101 användare")).toBeTruthy();

    // Someone else deactivates the last user, so page two is gone when it is turned to.
    total = 100;
    fireEvent.click(screen.getByRole("button", { name: "Gå till nästa sida" }));
    expect(await screen.findByText("100 användare")).toBeTruthy();
    expect(await screen.findByText("sida1@x.se")).toBeTruthy();
    expect(screen.getByRole("tab", { name: /^Aktiva/ }).textContent).toContain("100");
  });

  it("withholds both counts when the cached users outnumber the active accounts", async () => {
    searchParams.value = "";
    const pageSize = 3;
    let active = 4;
    const accounts = Array.from({ length: active }, (_, i) =>
      user({ id: String(i), email: `user${i}@x.se` })
    );
    serve(({ page }) => {
      const offset = (Number(page) - 1) * pageSize;
      return {
        pageSize,
        items: accounts.slice(offset, Math.min(offset + pageSize, active)),
        totalPages: Math.ceil(active / pageSize),
        totalCount: active,
        active
      };
    });
    renderUsers();
    await screen.findByText("4 användare");

    // Two accounts were deactivated. The second page redirects to a cached, full first page.
    active = 2;
    const refresh = Promise.withResolvers<void>();
    const serveNow = api.GET.getMockImplementation()!;
    api.GET.mockImplementation(
      async (path: string, init?: { params?: { query?: { page: number } } }) => {
        if (path === "/api/v1/admin/users/" && init?.params?.query?.page === 1)
          await refresh.promise;
        return serveNow(path, init);
      }
    );
    fireEvent.click(screen.getByRole("button", { name: "Gå till nästa sida" }));
    await waitFor(() =>
      expect(api.GET.mock.calls.filter(([path]) => path === "/api/v1/admin/users/")).toHaveLength(3)
    );
    function expectCachedUsers() {
      expect(screen.getAllByText(/^user\d+@x\.se$/)).toHaveLength(pageSize);
      expect(screen.queryByText(/^\d+ användare$/)).toBeNull();
      expect(within(screen.getByRole("tablist")).queryByText(/^\d+$/)).toBeNull();
    }
    expectCachedUsers();
    refresh.reject(new Error("offline"));
    const retry = await screen.findByRole("button", { name: /^Försök igen/ });
    expectCachedUsers();
    api.GET.mockImplementation(serveNow);
    fireEvent.click(retry);
    await screen.findByText("2 användare");
    expect(within(screen.getByRole("tablist")).getByText("2")).toBeTruthy();
    expect(screen.getAllByText(/^user\d+@x\.se$/)).toHaveLength(2);
  });

  it("fits a phone: page x of y instead of page numbers below the sm breakpoint", async () => {
    setViewport("phone");
    serve(() => ({ items: users, totalPages: 12 }));
    renderUsers();

    const pagination = await screen.findByRole("navigation", { name: "Sidnumrering" });
    expect(within(pagination).getByText("Sida 1 av 12")).toBeTruthy();
    expect(within(pagination).queryByRole("button", { name: "Gå till sida 2" })).toBeNull();
  });
});

describe("AdminUsersPage row actions", () => {
  beforeEach(() => {
    searchParams.value = "";
    api.POST.mockImplementation(() => ok({}));
    api.DELETE.mockImplementation(() => ok({}));
  });

  function openRowMenu(email: string) {
    const trigger = screen.getByRole("button", { name: `Fler åtgärder för ${email}` });
    trigger.focus();
    // jsdom does not turn Enter into a click; Astryx opens menus on the key.
    fireEvent.keyDown(trigger, { key: "Enter" });
    return document.getElementById(trigger.getAttribute("aria-controls")!)!;
  }

  it("deactivates a user, confirms it and keeps focus in the list", async () => {
    let list = users;
    serve(() => ({ items: list }));
    renderUsers();
    await screen.findByText("anna.lind@kommun.se");

    list = users.slice(1); // The deactivated user leaves the active tab.
    fireEvent.click(
      within(openRowMenu("anna.lind@kommun.se")).getByRole("menuitem", {
        name: "Avaktivera användare"
      })
    );

    await waitFor(() =>
      expect(api.POST).toHaveBeenCalledWith("/api/v1/admin/users/{username}/deactivate", {
        params: { path: { username: "anna.lind" } }
      })
    );
    expect(toast.success).toHaveBeenCalledWith("anna.lind@kommun.se avaktiverades");
    await waitFor(() => expect(screen.queryByText("anna.lind@kommun.se")).toBeNull());
    // The focused row is gone: focus moves to the list's panel, not <body>.
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("tabpanel")));
  });

  it("does not let admins deactivate or delete themselves", async () => {
    serve(() => ({ items: [user({ id: "me" })] }));
    renderUsers();
    await screen.findByText("anna.lind@kommun.se");

    const menu = openRowMenu("anna.lind@kommun.se");
    for (const name of ["Avaktivera användare", "Radera användare"]) {
      expect(within(menu).getByRole("menuitem", { name }).getAttribute("aria-disabled")).toBe(
        "true"
      );
    }
  });

  it("reactivates an inactive user", async () => {
    searchParams.value = "tab=inactive";
    serve(() => ({ items: [user({ state: "inactive", is_active: false })] }));
    renderUsers();
    await screen.findByText("anna.lind@kommun.se");

    fireEvent.click(
      within(openRowMenu("anna.lind@kommun.se")).getByRole("menuitem", {
        name: "Återaktivera användare"
      })
    );

    await waitFor(() =>
      expect(api.POST).toHaveBeenCalledWith("/api/v1/admin/users/{username}/reactivate", {
        params: { path: { username: "anna.lind" } }
      })
    );
    expect(toast.success).toHaveBeenCalledWith("anna.lind@kommun.se återaktiverades");
  });

  it("deletes a user after confirmation", async () => {
    let list = users;
    serve(() => ({ items: list }));
    renderUsers();
    await screen.findByText("per.berg@kommun.se");

    fireEvent.click(
      within(openRowMenu("per.berg@kommun.se")).getByRole("menuitem", {
        name: "Radera användare"
      })
    );
    const dialog = await screen.findByRole("alertdialog", { name: "Radera användare" });
    expect(within(dialog).getByText(/per\.berg@kommun\.se/)).toBeTruthy();
    list = users.slice(0, 1);
    fireEvent.click(within(dialog).getByRole("button", { name: "Ta bort" }));

    await waitFor(() =>
      expect(api.DELETE).toHaveBeenCalledWith("/api/v1/users/admin/{id}/", {
        params: { path: { id: "u2" } }
      })
    );
    expect(toast.success).toHaveBeenCalledWith("per.berg@kommun.se raderades");
    await waitFor(() => expect(screen.queryByText("per.berg@kommun.se")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("tabpanel")));
  });
});

it("restores users after clearing a phone filter with no matches", async () => {
  setViewport("phone");
  searchParams.value = "";
  serve((q) => ({ items: q.search_name ? [] : users }));
  renderUsers();
  await screen.findByRole("list", { name: "Aktiva användare" });
  fireEvent.click(screen.getByRole("button", { name: "Filter" }));
  const sheet = await screen.findByRole("dialog", { name: "Filter" });
  fireEvent.change(within(sheet).getByRole("textbox", { name: "Användarnamn" }), {
    target: { value: "ingen-sadan-anvandare" }
  });
  fireEvent.click(within(sheet).getByRole("button", { name: "Klar" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Filter" })).toBeNull());
  await screen.findByText("Inga användare hittades");
  expect(api.GET).toHaveBeenCalledWith(
    "/api/v1/admin/users/",
    usersQuery({ search_name: "ingen-sadan-anvandare" })
  );
  expect(screen.getByRole("button", { name: "Filter (1)" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Rensa filter" }));
  await screen.findByText("anna.lind@kommun.se");
  expect(screen.getByRole("list", { name: "Aktiva användare" })).toBeTruthy();
});
