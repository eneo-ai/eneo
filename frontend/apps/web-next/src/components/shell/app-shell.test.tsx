// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PHONE_SCREEN_QUERY } from "@/lib/hooks/use-media-match";
import { expectNameToHoldVisibleText, expectNoAxeViolations } from "@/test/axe";
import { router, setRoute } from "@/test/navigation";
import { renderInApp, testAppContext, testQueryClient } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { AppShellFrame } from "./app-shell";
import { OPEN_NAV_EVENT } from "./routes";
import { OWN_MOBILE_HEADER } from "./shell-context";
import { SIDE_NAV_COLLAPSED_COOKIE } from "./side-nav-preference";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));
// Stand-ins that show where the bells are placed (they have their own tests).
vi.mock("@/features/jobs/job-indicator", () => ({
  JobIndicator: () => <button type="button">Jobbklockan</button>
}));
vi.mock("@/features/api-keys/expiring-keys-notification", () => ({
  ExpiringKeysNotification: () => null
}));
vi.mock("@/features/whats-new/whats-new-provider", () => ({
  useWhatsNew: () => ({ enabled: false, hasUnseen: false })
}));
// The real palette, with a spy on when its module is first imported.
const paletteImported = vi.hoisted(() => vi.fn());
vi.mock("./command-palette", async (importOriginal) => {
  paletteImported();
  return importOriginal();
});

function seededClient() {
  const queryClient = testQueryClient();
  queryClient.setQueryData(["spaces"], []);
  queryClient.setQueryData(["dashboard"], { spaces: { items: [] } });
  return queryClient;
}

function renderShellWith(page: React.ReactNode, appContext = testAppContext()) {
  return renderInApp(<AppShellFrame>{page}</AppShellFrame>, {
    queryClient: seededClient(),
    appContext
  });
}

function renderShell() {
  return renderShellWith(<h1>Sidinnehåll</h1>);
}

beforeEach(() => setRoute("/spaces/list"));
afterEach(cleanup);

describe("AppShellFrame", () => {
  // First in the file: a test that opens the palette loads its module for the rest.
  it("loads the command palette module only when it first opens", async () => {
    renderShell();
    expect(paletteImported).not.toHaveBeenCalled();

    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true }));
    });
    // The module's first import is cold here, so it gets longer than the default second.
    expect(
      await screen.findByRole("dialog", { name: "Sök i Eneo" }, { timeout: 5000 })
    ).toBeTruthy();
    expect(paletteImported).toHaveBeenCalledOnce();
  });

  it("puts the skip link first and the page in main#main-content", async () => {
    const { container } = renderShell();
    const focusable = container.querySelectorAll<HTMLElement>(
      "a[href], button:not([disabled]), input, [tabindex]:not([tabindex='-1'])"
    );
    const skip = screen.getByRole("link", { name: "Hoppa till innehåll" });
    expect(focusable[0]).toBe(skip);
    expect(skip.getAttribute("href")).toBe("#main-content");

    const main = screen.getByRole("main");
    expect(main.id).toBe("main-content");
    expect(main.getAttribute("tabindex")).toBe("-1");
    expect(within(main).getByRole("heading", { name: "Sidinnehåll" })).toBeTruthy();
    expect(screen.getAllByRole("main")).toHaveLength(1);
    await expectNoAxeViolations(container);
  });

  it("switches the SideNav to admin mode under /admin", () => {
    setRoute("/admin/users");
    renderShell();
    expect(screen.getByRole("navigation", { name: "Administration" })).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Huvudmeny" })).toBeNull();
  });

  it("opens the command palette with Ctrl+K", async () => {
    renderShell();
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true }));
    });
    const dialog = await screen.findByRole("dialog", { name: "Sök i Eneo" });
    expect(
      within(dialog).getByRole("combobox", {
        name: "Sök bland assistenter, ytor, konversationer, kunskap och åtgärder"
      })
    ).toBeTruthy();

    // Ctrl+K from the palette's own search field closes it again.
    fireEvent.keyDown(within(dialog).getByRole("combobox"), { key: "k", ctrlKey: true });
    await waitFor(() => expect(dialog.hasAttribute("open")).toBe(false));
  });

  it("leaves Ctrl+K alone while the user types in a field", () => {
    renderShellWith(<textarea aria-label="Meddelande" />);
    const field = screen.getByRole("textbox", { name: "Meddelande" });
    const event = new KeyboardEvent("keydown", {
      key: "k",
      ctrlKey: true,
      bubbles: true,
      cancelable: true
    });
    act(() => {
      field.dispatchEvent(event);
    });
    expect(event.defaultPrevented).toBe(false);
    expect(screen.queryByRole("dialog", { name: "Sök i Eneo" })).toBeNull();
  });

  it("opens the app's one create-space dialog from the SideNav", async () => {
    renderShellWith(<h1>Sidinnehåll</h1>, testAppContext({ permissions: ["shared_spaces"] }));
    // The form exists only while the dialog is open: no stray Namn field.
    expect(screen.queryByLabelText(/Namn/)).toBeNull();

    // From the space switcher at the top of the sidebar, as in the Svelte app.
    fireEvent.click(screen.getByRole("button", { name: "Välj en yta, Öppna meny" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Skapa en ny yta" }));

    const dialog = await screen.findByRole("dialog", { name: "Skapa en ny yta" });
    expect(within(dialog).getByLabelText(/Namn/)).toBeTruthy();
  });

  it("does not open the palette over another dialog", () => {
    renderShellWith(
      <dialog open aria-label="Bekräfta">
        …
      </dialog>
    );
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true }));
    });
    expect(screen.queryByRole("dialog", { name: "Sök i Eneo" })).toBeNull();
  });
});

describe("AppShellFrame breakpoint", () => {
  it("switches to the phone's navigation on a phone's layout, the shell's CSS `phone:` variant", () => {
    const matchMedia = vi.spyOn(window, "matchMedia");
    renderShell();
    expect(matchMedia.mock.calls.map(([query]) => query)).toContain(PHONE_SCREEN_QUERY);
    matchMedia.mockRestore();
  });

  it("gives a phone turned sideways the top bar's menu and the drawer, not the icon rail", async () => {
    setViewport("phone-landscape");
    renderShell();
    fireEvent.click(screen.getByRole("button", { name: "Öppna menyn" }));
    const drawer = await screen.findByRole("dialog", { name: "Meny" });
    expect(within(drawer).getByRole("navigation", { name: "Huvudmeny" })).toBeTruthy();
  });
});

describe("AppShellFrame on a phone", () => {
  beforeEach(() => setViewport("phone"));

  it("gives way to a page's own header in CSS", () => {
    // No state and no route list: the top bar is in every render and the
    // frame's :has() hides it while the page carries OWN_MOBILE_HEADER, so it
    // is right before hydration, while a page streams in and when a chat
    // fails. jsdom applies no stylesheet; tests/shell-headers.spec.ts checks
    // what users see.
    setRoute("/spaces/s1/chat");
    const { container } = renderInApp(
      <AppShellFrame>
        <div {...OWN_MOBILE_HEADER} />
      </AppShellFrame>,
      { queryClient: seededClient() }
    );
    const topBar = container.querySelector("header");
    expect(topBar?.className).toContain("group-has-[[data-own-mobile-header]]/shell:hidden");
    // A space's header replaces it on phones only (OWN_PHONE_HEADER).
    expect(topBar?.className).toContain("phone:group-has-[[data-own-phone-header]]/shell:hidden");
    expect(
      topBar?.closest('[class~="group/shell"]')?.querySelector("[data-own-mobile-header]")
    ).toBeTruthy();
  });

  it("opens the drawer from the top bar and closes it with Escape", async () => {
    renderShell();
    const menuButton = screen.getByRole("button", { name: "Öppna menyn" });
    expect(menuButton.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(menuButton);

    const drawer = await screen.findByRole("dialog", { name: "Meny" });
    expect(menuButton.getAttribute("aria-expanded")).toBe("true");
    expect(menuButton.getAttribute("aria-controls")).toBe(drawer.id);
    expect(within(drawer).getByRole("navigation", { name: "Huvudmeny" })).toBeTruthy();
    await expectNoAxeViolations(document.body);

    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(menuButton.getAttribute("aria-expanded")).toBe("false"));
  });

  it("opens Konto from the drawer's profile row, a link and not a menu on a menu (decision 22)", async () => {
    setRoute("/account");
    renderShell();
    const menuButton = screen.getByRole("button", { name: "Öppna menyn" });
    fireEvent.click(menuButton);
    const drawer = await screen.findByRole("dialog", { name: "Meny" });

    const name = "Anna Lind, Sundsvalls kommun: konto och inställningar";
    const profile = within(drawer).getByRole("link", { name });
    expect(profile.getAttribute("href")).toBe("/account");
    expectNameToHoldVisibleText(profile, name);
    expect(within(drawer).queryByRole("button", { name: /konto och inställningar/ })).toBeNull();
    // Already on Konto, so no new path closes the drawer: the row does. (jsdom
    // cannot follow the link itself.)
    const stay = (event: Event) => event.preventDefault();
    window.addEventListener("click", stay);
    fireEvent.click(profile);
    window.removeEventListener("click", stay);
    await waitFor(() => expect(menuButton.getAttribute("aria-expanded")).toBe("false"));
  });

  it("opens the drawer when the chat's header asks for it, with the bells in it", async () => {
    setRoute("/spaces/s1/chat");
    renderShell();
    // Chat routes have no top bar: the drawer is where the bells are.
    act(() => {
      window.dispatchEvent(new CustomEvent(OPEN_NAV_EVENT));
    });
    await waitFor(() =>
      expect(screen.getByRole("dialog", { name: "Meny" }).hasAttribute("open")).toBe(true)
    );
    const drawer = screen.getByRole("dialog", { name: "Meny" });
    expect(within(drawer).getByRole("button", { name: "Jobbklockan" })).toBeTruthy();
  });

  it("keeps the home link a 44 px target when only the mark shows", () => {
    // Below 360px the link holds the 24 px mark alone; without min-w-11 it was
    // 32 px wide. jsdom applies no CSS, so the class is what is checked;
    // tests/responsive-contract.spec.ts measures it at 320px.
    renderShell();
    const home = within(screen.getByRole("banner")).getByRole("link", {
      name: "Eneo, till startsidan"
    });
    expect(home.className).toMatch(/(^| )h-11( |$)/);
    expect(home.className).toMatch(/(^| )min-w-11( |$)/);
    expect(home.className).toMatch(/(^| )shrink-0( |$)/);
  });

  it("opens search from the top bar", async () => {
    renderShell();
    const topBar = screen.getByRole("banner");
    fireEvent.click(within(topBar).getByRole("button", { name: "Sök" }));
    expect(await screen.findByRole("dialog", { name: "Sök i Eneo" })).toBeTruthy();
  });

  it("closes the drawer when the palette opens a result on the same page", async () => {
    setRoute("/spaces/personal/chat");
    renderShell();
    const menuButton = screen.getByRole("button", { name: "Öppna menyn" });
    fireEvent.click(menuButton);
    const drawer = await screen.findByRole("dialog", { name: "Meny" });

    // "Sök" in the drawer opens the palette over it.
    fireEvent.click(within(drawer).getByRole("button", { name: "Sök" }));
    const palette = await screen.findByRole("dialog", { name: "Sök i Eneo" });
    fireEvent.click(await within(palette).findByRole("option", { name: /Ny konversation/ }));

    // Same path, so no pathname change closes the drawer: the palette does.
    expect(router.push).toHaveBeenCalledWith("/spaces/personal/chat");
    await waitFor(() => expect(menuButton.getAttribute("aria-expanded")).toBe("false"));
  });
});

describe("AppShellFrame on an iPad", () => {
  it.each(["tablet-portrait", "tablet-landscape"] as const)(
    "shows the side navigation as an icon rail, without a menu button (%s)",
    (viewport) => {
      setViewport(viewport);
      renderShell();
      expect(screen.queryByRole("button", { name: "Öppna menyn" })).toBeNull();
      // Touch keeps the navigation built for it (#1328): every space, no top bar.
      expect(screen.getByRole("navigation", { name: "Huvudmeny" })).toBeTruthy();
      expect(screen.queryByRole("navigation", { name: "Huvudområden" })).toBeNull();
      expect(screen.getByRole("button", { name: "Fäll ut sidomenyn" })).toBeTruthy();
    }
  );

  it("closes the open drawer when a phone's window widens to a tablet's and hands focus to the page", async () => {
    setViewport("phone");
    renderShell();
    fireEvent.click(screen.getByRole("button", { name: "Öppna menyn" }));
    const drawer = await screen.findByRole("dialog", { name: "Meny" });
    within(drawer).getByRole("link", { name: "Dina ytor" }).focus();

    act(() => setViewport("tablet-portrait"));
    expect(screen.queryByRole("dialog", { name: "Meny" })).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("main"));
  });

  it("marks the icon rail for pages that name their place while it is collapsed", () => {
    // A small laptop, with a mouse: a tablet's rail lists every space instead.
    setViewport({ width: 1024, height: 768, pointer: "fine" });
    const { container } = renderShell();
    expect(container.querySelector("[data-side-nav-rail]")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Fäll ut sidomenyn" }));
    expect(container.querySelector("[data-side-nav-rail]")).toBeNull();
    document.cookie = `${SIDE_NAV_COLLAPSED_COOKIE}=; max-age=0; path=/`;
  });

  it("leaves focus alone on first paint", () => {
    setViewport("tablet-landscape");
    renderShell();
    expect(document.activeElement).toBe(document.body);
  });
});
