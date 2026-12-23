// @vitest-environment jsdom
import { SideNav } from "@astryxdesign/core/SideNav";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { browserApi } from "@/lib/api/browser";
import { recentConversationsQueryOptions, type RecentConversation } from "@/lib/api/conversations";
import { EneoApiError } from "@/lib/api/errors";
import type { Permission } from "@/lib/auth/permissions";
import { expectNoAxeViolations } from "@/test/axe";
import { setRoute } from "@/test/navigation";
import { noopShell, renderInApp, testAppContext, testQueryClient } from "@/test/render";
import { spaceQueryOptions, spacesListQueryOptions, type Space } from "../space";
import { makeSpace } from "../testing/space-fixture";
import {
  SpaceNavHeading,
  SpaceNavSections,
  SpacesListNavHeading,
  SpacesListNavSections
} from "./space-nav";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));

const SHARED = makeSpace({ overrides: { id: "s1", name: "Upphandling" } });
const OTHER = makeSpace({ overrides: { id: "s2", name: "Socialtjänst" } });
const PERSONAL = makeSpace({
  permissions: ["read"],
  overrides: {
    id: "p",
    name: "Personal",
    personal: true,
    members: { items: [], count: 0, permissions: [] }
  }
});
const ORG = makeSpace({ overrides: { id: "o", name: "Org", organization: true } });

function client(spaces: Record<string, Space | undefined>) {
  const queryClient = testQueryClient();
  for (const [routeId, space] of Object.entries(spaces)) {
    if (space) queryClient.setQueryData(spaceQueryOptions(browserApi, routeId).queryKey, space);
  }
  queryClient.setQueryData(spacesListQueryOptions(browserApi).queryKey, [
    SHARED,
    OTHER,
    PERSONAL,
    ORG
  ]);
  return queryClient;
}

function renderNav(
  route: string,
  {
    spaces = { s1: SHARED, personal: PERSONAL, organization: ORG } as Record<
      string,
      Space | undefined
    >,
    permissions = ["shared_spaces"] as Permission[],
    list = false,
    queryClient = client(spaces)
  } = {}
) {
  setRoute(route);
  const shell = { ...noopShell, openCreateSpace: vi.fn() };
  const utils = renderInApp(
    <SideNav
      aria-label="Ytans navigering"
      header={list ? <SpacesListNavHeading /> : <SpaceNavHeading />}
    >
      {list ? <SpacesListNavSections /> : <SpaceNavSections />}
    </SideNav>,
    { queryClient, appContext: testAppContext({ permissions }), shell }
  );
  return { ...utils, shell, queryClient };
}

const links = () =>
  screen.getAllByRole("link").map((link) => ({
    name: link.textContent,
    href: link.getAttribute("href"),
    current: link.getAttribute("aria-current") === "page"
  }));

/** A chat with the personal assistant: its row has no partner label. */
const RECENT: RecentConversation = {
  id: "c1",
  name: "Upphandlingsanalys mot LOU",
  created_at: "2026-09-26T10:00:00Z",
  last_activity_at: "2026-09-26T10:00:00Z",
  partner: { type: "default-assistant", id: "d", name: "Eneo" },
  space: { id: "p", name: "Personal", personal: true, organization: false }
};

function withRecentChat() {
  const queryClient = client({ personal: PERSONAL });
  queryClient.setQueryData(recentConversationsQueryOptions(browserApi).queryKey, [RECENT]);
  return queryClient;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.localStorage.clear();
});

describe("SpaceNav", () => {
  it("lists a shared space's sections in Svelte's order, marking the current one", () => {
    renderNav("/spaces/s1/knowledge");
    expect(links()).toEqual([
      { name: "Översikt", href: "/spaces/s1/overview", current: false },
      { name: "Assistenter", href: "/spaces/s1/assistants", current: false },
      { name: "Appar", href: "/spaces/s1/apps", current: false },
      { name: "Kunskap", href: "/spaces/s1/knowledge", current: true },
      { name: "Skills", href: "/spaces/s1/skills", current: false },
      { name: "Medlemmar", href: "/spaces/s1/members", current: false },
      { name: "Inställningar", href: "/spaces/s1/settings", current: false }
    ]);
    // A divider before Medlemmar, as in SpaceMenu.svelte.
    expect(screen.getAllByRole("separator")).toHaveLength(1);
  });

  it("starts the personal space with Chatt under a fixed heading", () => {
    renderNav("/spaces/personal/chat");
    expect(screen.getByText("Personlig yta")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Öppna meny/ })).toBeNull();
    expect(links()[0]).toEqual({
      name: "Chatt",
      href: "/spaces/personal/chat?tab=chat",
      current: true
    });
    // No chats yet: no list, and no divider left hanging under Skills.
    expect(screen.queryByRole("button", { name: "Senaste chattar" })).toBeNull();
    expect(screen.getAllByRole("separator")).toHaveLength(1);
  });

  it("lists the personal space's latest chats after a divider, under a heading that folds them", async () => {
    const { container } = renderNav("/spaces/personal/chat", { queryClient: withRecentChat() });
    const toggle = screen.getByRole("button", { name: "Senaste chattar" });
    const group = screen.getByRole("group", { name: "Senaste chattar" });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(toggle.getAttribute("aria-controls")).toBe(group.id);
    expect(within(group).getByRole("link", { name: RECENT.name })).toBeTruthy();
    expect(screen.getAllByRole("separator")).toHaveLength(2);
    await expectNoAxeViolations(container);
  });

  it("keeps the latest chats folded away on the next visit", () => {
    const first = renderNav("/spaces/personal/chat", { queryClient: withRecentChat() });
    fireEvent.click(screen.getByRole("button", { name: "Senaste chattar" }));
    expect(screen.queryByRole("link", { name: RECENT.name })).toBeNull();
    first.unmount();

    renderNav("/spaces/personal/chat", { queryClient: withRecentChat() });
    const toggle = screen.getByRole("button", { name: "Senaste chattar" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(screen.getByRole("link", { name: RECENT.name })).toBeTruthy();
  });

  it("marks an open chat in the list, and Chatt while the list is folded away", () => {
    renderNav(`/spaces/personal/chat?session_id=${RECENT.id}`, { queryClient: withRecentChat() });
    const current = () => links().filter((link) => link.current);
    expect(current()).toEqual([
      { name: RECENT.name, href: `/spaces/personal/chat?session_id=${RECENT.id}`, current: true }
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Senaste chattar" }));
    expect(current().map((link) => link.name)).toEqual(["Chatt"]);
  });

  it("marks Assistenter, not Chatt, on a chat with an assistant", () => {
    renderNav("/spaces/personal/chat?type=assistant&id=a1");
    const current = links().filter((link) => link.current);
    expect(current.map((link) => link.name)).toEqual(["Assistenter"]);
  });

  it("gives the organisation space a fixed heading and its sections", () => {
    renderNav("/spaces/organization/knowledge");
    expect(screen.getByText("Organisationsyta")).toBeTruthy();
    expect(links().map((link) => link.name)).toEqual(["Kunskap", "Skills", "Inställningar"]);
  });

  it("switches between shared spaces and creates one from the heading's menu", () => {
    const { shell } = renderNav("/spaces/s1/overview");
    fireEvent.click(screen.getByRole("button", { name: "Upphandling, Öppna meny" }));
    const items = screen.getAllByRole("menuitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "Dina ytor",
      "Upphandling",
      "Socialtjänst",
      "Skapa en ny yta"
    ]);
    expect(items[1]?.getAttribute("aria-current")).toBe("true");
    expect(items[2]?.getAttribute("href")).toBe("/spaces/s2/overview");
    fireEvent.click(items[3]!);
    expect(shell.openCreateSpace).toHaveBeenCalled();
  });

  it("moves one row per arrow key", () => {
    renderNav("/spaces/s1/overview");
    fireEvent.click(screen.getByRole("button", { name: "Upphandling, Öppna meny" }));
    const [yours, current, other] = screen.getAllByRole("menuitem");
    yours!.focus();
    fireEvent.keyDown(yours!, { key: "ArrowDown" });
    expect(document.activeElement).toBe(current);
    fireEvent.keyDown(current!, { key: "ArrowDown" });
    expect(document.activeElement).toBe(other);
  });

  it("leaves Tab to the focus trap and ⌘K to the palette while the switcher is open", () => {
    renderNav("/spaces/s1/overview");
    fireEvent.click(screen.getByRole("button", { name: "Upphandling, Öppna meny" }));
    const seen: { key: string; taken: boolean }[] = [];
    const listen = (event: Event) =>
      void seen.push({
        key: (event as globalThis.KeyboardEvent).key,
        taken: event.defaultPrevented
      });
    document.addEventListener("keydown", listen);
    const row = screen.getByRole("menuitem", { name: "Socialtjänst" });
    for (const key of ["Tab", "k", "ArrowDown"]) {
      fireEvent.keyDown(row, { key, metaKey: key === "k" });
    }
    document.removeEventListener("keydown", listen);
    // The menu takes its own list keys and nothing else.
    expect(seen).toEqual([
      { key: "Tab", taken: false },
      { key: "k", taken: false },
      { key: "ArrowDown", taken: true }
    ]);
  });

  it("leaves out the spaces' scroll area when it has no rows: an empty Tab stop", () => {
    const queryClient = client({ s1: SHARED });
    queryClient.setQueryData(spacesListQueryOptions(browserApi).queryKey, [PERSONAL, ORG]);
    renderNav("/spaces/s1/overview", { queryClient });
    fireEvent.click(screen.getByRole("button", { name: "Upphandling, Öppna meny" }));
    expect(screen.queryByRole("group", { name: "Dina ytor" })).toBeNull();
  });

  it("says the list failed and offers a retry instead of showing no spaces", async () => {
    const queryClient = client({ s1: SHARED });
    const { queryKey } = spacesListQueryOptions(browserApi);
    queryClient.removeQueries({ queryKey, exact: true });
    const list = vi.spyOn(browserApi, "GET").mockRejectedValue(new Error("down"));
    renderNav("/spaces/s1/overview", { queryClient });
    fireEvent.click(screen.getByRole("button", { name: "Upphandling, Öppna meny" }));
    const retry = await screen.findByRole("menuitem", { name: /^Försök ladda ytorna igen/ });
    expect(retry.textContent).toContain("Ytorna kunde inte laddas.");
    const calls = list.mock.calls.length;
    fireEvent.click(retry);
    expect(list.mock.calls.length).toBeGreaterThan(calls);
  });

  it("keeps Dina ytor and Skapa en ny yta outside the spaces' scroll area", () => {
    renderNav("/spaces/s1/overview");
    fireEvent.click(screen.getByRole("button", { name: "Upphandling, Öppna meny" }));
    const scroll = screen.getByRole("menuitem", { name: "Socialtjänst" }).parentElement!;
    expect(scroll.className).toMatch(/(^| )max-h-\[50dvh\]( |$)/);
    expect(scroll.className).toMatch(/(^| )overflow-y-auto( |$)/);
    expect(scroll.contains(screen.getByRole("menuitem", { name: "Dina ytor" }))).toBe(false);
    expect(scroll.contains(screen.getByRole("menuitem", { name: "Skapa en ny yta" }))).toBe(false);
  });

  it("closes on a pick, in the full sidebar too, where the heading stays mounted", () => {
    const proto = HTMLElement.prototype as Partial<HTMLElement>;
    const hidePopover = vi.fn();
    proto.hidePopover = hidePopover;
    try {
      renderNav("/spaces/s1/overview");
      fireEvent.click(screen.getByRole("button", { name: "Upphandling, Öppna meny" }));
      fireEvent.click(screen.getByRole("menuitem", { name: "Socialtjänst" }));
      expect(hidePopover).toHaveBeenCalled();
    } finally {
      delete proto.hidePopover;
    }
  });

  it("mounts a row per space only once the switcher opens, where popovers are native", () => {
    // A browser with the Popover API: opening fires beforetoggle on the menu's popover.
    const proto = HTMLElement.prototype as Partial<HTMLElement>;
    proto.showPopover = function (this: HTMLElement) {
      this.dispatchEvent(Object.assign(new Event("beforetoggle"), { newState: "open" }));
    };
    proto.hidePopover = () => {};
    try {
      renderNav("/spaces/s1/overview");
      expect(screen.queryByText("Socialtjänst")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Upphandling, Öppna meny" }));
      expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
        "Dina ytor",
        "Upphandling",
        "Socialtjänst",
        "Skapa en ny yta"
      ]);
    } finally {
      delete proto.showPopover;
      delete proto.hidePopover;
    }
  });

  it("offers Skapa en ny yta only with the shared_spaces permission", () => {
    renderNav("/spaces/s1/overview", { permissions: [] });
    fireEvent.click(screen.getByRole("button", { name: "Upphandling, Öppna meny" }));
    expect(screen.queryByRole("menuitem", { name: "Skapa en ny yta" })).toBeNull();
  });

  it("shows the classification under the space's name", () => {
    const classified = makeSpace({
      overrides: {
        id: "s1",
        name: "Upphandling",
        security_classification: {
          id: "c1",
          name: "Intern",
          security_level: 1
        } as Space["security_classification"]
      }
    });
    renderNav("/spaces/s1/overview", { spaces: { s1: classified } });
    // The closed menu repeats the heading (Astryx mounts it eagerly).
    expect(screen.getAllByText("Intern").length).toBeGreaterThan(0);
  });

  it("shows a skeleton while the space loads, then its sections", () => {
    renderNav("/spaces/s9/overview", { spaces: {} });
    expect(screen.queryAllByRole("link")).toHaveLength(0);
  });

  it("offers a retry when the route could not load the space", async () => {
    const queryClient = client({});
    vi.spyOn(browserApi, "GET").mockRejectedValue(new Error("boom"));
    // The route's loader fetched it and failed; the sidebar only reads that.
    await queryClient.query(spaceQueryOptions(browserApi, "s9")).catch(() => {});
    renderNav("/spaces/s9/overview", { queryClient });
    expect(await screen.findByRole("button", { name: "Försök ladda ytorna igen" })).toBeTruthy();
  });

  it("never requests the space itself: the route's loader owns that", () => {
    const get = vi.spyOn(browserApi, "GET");
    renderNav("/spaces/s9/overview", { spaces: {} });
    expect(get).not.toHaveBeenCalledWith("/api/v1/spaces/{id}/", expect.anything());
  });

  it("keeps the cached sections when a background refresh fails", async () => {
    const { queryClient } = renderNav("/spaces/s1/overview");
    const get = vi.spyOn(browserApi, "GET").mockRejectedValue(new Error("boom"));
    // A page's own reader refreshes the cached space and fails.
    await act(async () => {
      await queryClient
        .query({ ...spaceQueryOptions(browserApi, "s1"), staleTime: 0, retry: false })
        .catch(() => {});
      // Let Query notify the sidebar of the failure before looking at it.
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(get).toHaveBeenCalled();
    expect(queryClient.getQueryState(spaceQueryOptions(browserApi, "s1").queryKey)?.status).toBe(
      "error"
    );
    expect(links().map((link) => link.name)).toContain("Översikt");
    expect(screen.queryByRole("button", { name: "Försök ladda ytorna igen" })).toBeNull();
  });

  it.each([
    ["is gone", 404],
    ["may no longer be opened", 403]
  ])("drops a cached space once it %s (%s)", async (_, status) => {
    const { queryClient } = renderNav("/spaces/s1/overview");
    vi.spyOn(browserApi, "GET").mockRejectedValue(new EneoApiError("Refused", { status }));
    await act(() =>
      queryClient
        .query({ ...spaceQueryOptions(browserApi, "s1"), staleTime: 0, retry: false })
        .catch(() => {})
    );
    await waitFor(() => expect(screen.queryAllByRole("link")).toHaveLength(0));
    expect(screen.queryByText("Upphandling")).toBeNull();
  });

  it("shows Välj en yta and Dina ytor on the spaces list", () => {
    renderNav("/spaces/list", { list: true });
    expect(screen.getAllByText("Välj en yta").length).toBeGreaterThan(0);
    expect(links()).toEqual([{ name: "Dina ytor", href: "/spaces/list", current: true }]);
  });

  it("has no axe violations", async () => {
    const { container } = renderNav("/spaces/s1/overview");
    await expectNoAxeViolations(container);
  });
});
