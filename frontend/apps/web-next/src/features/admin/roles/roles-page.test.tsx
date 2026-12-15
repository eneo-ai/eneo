// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { sessionKeys } from "@/lib/api/session";
import { expectNoAxeViolations } from "@/test/axe";
import { bannerOf } from "@/test/banners";

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
const remove = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/browser", () => ({ browserApi: { GET: get, POST: post, DELETE: remove } }));
vi.mock("@/components/providers/app-context", () => ({
  useAppContext: () => ({ tenant: { default_role_id: "default" } })
}));
vi.mock("use-intl", () => ({
  useTranslations: () => (key: string) => key,
  useLocale: () => "en"
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { toast as sonner } from "sonner";
import { RolesPage } from "./roles-page";

/** What a support request quotes, under the user's language labels. */
const REFERENCES = { description: "error_id: error-1 · trace_id: trace-1" };

const ok = (data: unknown) =>
  Promise.resolve({ data, response: new Response("{}", { status: 200 }) });
const defaultRole = { id: "default", name: "Everyone", permissions: ["personal_chat"] };
const customRole = {
  id: "custom",
  name: "Manager",
  permissions: ["admin"],
  predefined_source: "Admin"
};
const roleResponse = {
  roles: { items: [customRole], count: 1 },
  predefined_roles: { items: [defaultRole], count: 1 }
};

beforeEach(() => {
  get.mockImplementation((path: string) =>
    path === "/api/v1/roles/"
      ? ok(roleResponse)
      : path === "/api/v1/roles/permissions/"
        ? ok([
            { name: "personal_chat", description: "Chat" },
            { name: "admin", description: "Admin" },
            { name: "retention_manage", description: "Manage retention" },
            { name: "retention_holds", description: "Legal holds" }
          ])
        : ok([{ name: "Reader", permissions: ["personal_chat"] }])
  );
  post.mockImplementation(() => ok(customRole));
  remove.mockImplementation(() => ok(customRole));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <RolesPage />
    </QueryClientProvider>
  );
  return vi.spyOn(client, "invalidateQueries");
}

function openActions(row: HTMLElement) {
  const trigger = within(row).getByRole("button", { name: "ui_more_actions_for" });
  trigger.focus();
  // jsdom does not turn Enter into a click; Astryx opens menus on the key.
  fireEvent.keyDown(trigger, { key: "Enter" });
  const menu = document.getElementById(trigger.getAttribute("aria-controls")!);
  if (!menu) throw new Error("Role actions menu missing");
  return { trigger, menu };
}

describe("role administration", () => {
  it("shows skeleton rows while loading and the shared error state with a retry", async () => {
    get.mockImplementationOnce(() => Promise.reject(new Error("boom")));
    show();
    expect(screen.getByRole("status").getAttribute("aria-busy")).toBe("true");

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("query_error_title");
    expect(screen.queryByRole("list", { name: "roles" })).toBeNull();

    // The alert is the banner's message; its retry sits beside it in the same banner.
    const banner = bannerOf(alert);
    fireEvent.click(within(banner).getByRole("button", { name: "retry" }));
    expect(await screen.findByRole("list", { name: "roles" })).toBeTruthy();
  });
  it("shows the default role and searches the permissions granted by a role", async () => {
    show();
    expect(await screen.findByText("Everyone")).toBeTruthy();
    // A status, not a second primary: never the accent fill of "Skapa roll".
    expect(screen.getByText("roles_default_badge").getAttribute("data-variant")).toBe("secondary");
    // The actions wrap on a phone instead of running out of the card (320 px).
    const actions = screen.getAllByRole("button", { name: /^edit$|Redigera/ })[0]!.parentElement!;
    expect(actions.className).toContain("flex-wrap");
    // Beside them, the name is centred on their line (it sat 10 px higher on an iPad).
    expect(actions.parentElement!.className).toContain("sm:items-center");
    expect(actions.parentElement!.className).not.toContain("sm:items-start");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "permission_admin" } });
    expect(screen.getByText("Manager")).toBeTruthy();
    expect(screen.queryByText("Everyone")).toBeNull();
  });

  it("names the retention permissions with the catalog's wording", async () => {
    show();
    await screen.findByText("Everyone");
    fireEvent.click(screen.getByRole("button", { name: "create_role" }));
    const dialog = screen.getByRole("dialog");
    for (const key of ["permission_retention_manage", "permission_retention_holds"]) {
      expect(within(dialog).getByText(key)).toBeTruthy();
      expect(within(dialog).getByText(`${key}_description`)).toBeTruthy();
    }
  });

  it("grants the retention permissions to a role", async () => {
    show();
    const row = (await screen.findByText("Manager")).closest("article")!;
    fireEvent.click(within(row).getByRole("button", { name: "edit" }));
    const dialog = screen.getByRole("dialog");
    for (const name of ["permission_retention_manage", "permission_retention_holds"]) {
      fireEvent.click(within(dialog).getByRole("checkbox", { name: new RegExp(`^${name} `) }));
    }
    fireEvent.click(within(dialog).getByRole("button", { name: "save_changes" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/roles/{role_id}/", {
        params: { path: { role_id: "custom" } },
        body: { permissions: ["admin", "retention_manage", "retention_holds"] }
      })
    );
  });

  it("creates a role from selected template permissions", async () => {
    show();
    await screen.findByText("Everyone");
    fireEvent.click(screen.getByRole("button", { name: "create_role" }));
    fireEvent.change(screen.getByLabelText("role_name"), { target: { value: "Readers" } });
    fireEvent.click(screen.getByRole("button", { name: "Reader" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "create_role" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/roles/", {
        body: { name: "Readers", permissions: ["personal_chat"] }
      })
    );
  });

  it("shows a missing name at the field on save, and sends nothing unchanged", async () => {
    show();
    await screen.findByText("Everyone");
    fireEvent.click(screen.getByRole("button", { name: "create_role" }));
    const dialog = screen.getByRole("dialog");
    const create = within(dialog).getByRole("button", { name: "create_role" });
    // Never disabled: a disabled button says nothing about what is missing.
    expect((create as HTMLButtonElement).disabled).toBe(false);

    fireEvent.click(create);
    const name = screen.getByLabelText("role_name");
    expect(name.getAttribute("aria-invalid")).toBe("true");
    const [problem, hint] = name.getAttribute("aria-describedby")!.split(" ");
    expect(document.getElementById(problem!)?.textContent).toBe("required_field");
    expect(document.getElementById(hint!)?.textContent).toBe("descriptive_name_for_this_role");
    expect(document.activeElement).toBe(name);
    expect(post).not.toHaveBeenCalled();

    // An edit that changes nothing just closes.
    fireEvent.click(within(dialog).getByRole("button", { name: "cancel" }));
    const row = (await screen.findByText("Manager")).closest("article")!;
    fireEvent.click(within(row).getByRole("button", { name: "edit" }));
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "save_changes" })
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(post).not.toHaveBeenCalled();
  });

  it("toasts a refused save or delete with its message and support references", async () => {
    const refused = () =>
      Promise.resolve({
        error: { message: "Name taken", eneo_error_code: 9017, error_id: "error-1" },
        response: new Response("{}", { status: 409, headers: { "x-trace-id": "trace-1" } })
      });
    const toastError = vi.mocked(sonner.error);
    post.mockImplementation(refused);
    remove.mockImplementation(refused);
    show();
    await screen.findByText("Everyone");
    fireEvent.click(screen.getByRole("button", { name: "create_role" }));
    fireEvent.change(screen.getByLabelText("role_name"), { target: { value: "Readers" } });
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "create_role" })
    );
    const toasted = ["eneo_error_9017", expect.objectContaining(REFERENCES)];
    await waitFor(() => expect(toastError).toHaveBeenCalledWith(...toasted));

    toastError.mockClear();
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "cancel" }));
    const { menu } = openActions(screen.getByText("Manager").closest("article")!);
    fireEvent.click(within(menu).getByRole("menuitem", { name: "delete_role" }));
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "delete" })
    );
    await waitFor(() => expect(toastError).toHaveBeenCalledWith(...toasted));
  });

  it("updates only changed fields and refreshes the role list", async () => {
    show();
    const row = (await screen.findByText("Manager")).closest("article");
    if (!row) throw new Error("Role row missing");
    fireEvent.click(within(row).getByRole("button", { name: "edit" }));
    fireEvent.change(screen.getByLabelText("role_name"), { target: { value: "Operations" } });
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "save_changes" })
    );
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/roles/{role_id}/", {
        params: { path: { role_id: "custom" } },
        body: { name: "Operations" }
      })
    );
  });

  it("requires confirmation before changing the default and prevents deleting it", async () => {
    const invalidate = show();
    const defaultRow = (await screen.findByText("Everyone")).closest("article");
    const customRow = screen.getByText("Manager").closest("article");
    if (!defaultRow || !customRow) throw new Error("Role row missing");
    const { menu } = openActions(customRow);
    expect(within(menu).getByRole("menuitem", { name: "reset_to_template" })).toBeTruthy();
    expect(within(menu).getByRole("menuitem", { name: "delete_role" })).toBeTruthy();
    fireEvent.click(within(menu).getByRole("menuitem", { name: "set_as_default_role" }));
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "confirm" })
    );
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/roles/{role_id}/set-default/", {
        params: { path: { role_id: "custom" } }
      })
    );
    expect(invalidate).toHaveBeenCalledWith({ queryKey: sessionKeys.tenant });
  });

  it("shows the default role's Delete disabled, with the reason in the menu", async () => {
    show();
    // The default role has no template, so Delete is its menu's only item.
    const defaultRow = (await screen.findByText("Everyone")).closest("article");
    if (!defaultRow) throw new Error("Role row missing");
    const { menu } = openActions(defaultRow);

    const remove = within(menu).getByRole("menuitem", { name: /^delete_role/ });
    expect(remove.getAttribute("aria-disabled")).toBe("true");
    expect(within(menu).getByText("roles_cannot_delete_default")).toBeTruthy();
    expect(within(menu).queryByRole("menuitem", { name: "set_as_default_role" })).toBeNull();
    fireEvent.click(remove);
    expect(screen.queryByRole("alertdialog")).toBeNull();
    await expectNoAxeViolations(document.body);
  });

  it("names the flow permissions and says what each allows", async () => {
    get.mockImplementation((path: string) =>
      path === "/api/v1/roles/"
        ? ok(roleResponse)
        : path === "/api/v1/roles/permissions/"
          ? ok(
              ["flows_view", "flows_run", "flows_manage", "flows_trace"].map((name) => ({
                name,
                description: `${name} (backend)`
              }))
            )
          : ok([])
    );
    show();
    await screen.findByText("Everyone");
    fireEvent.click(screen.getByRole("button", { name: "create_role" }));
    const dialog = screen.getByRole("dialog");

    for (const name of ["flows_view", "flows_run", "flows_manage", "flows_trace"]) {
      expect(within(dialog).getByText(`flow_admin_permission_${name}`)).toBeTruthy();
      expect(within(dialog).getByText(`flow_admin_permission_${name}_description`)).toBeTruthy();
      expect(within(dialog).queryByText(`${name} (backend)`)).toBeNull();
    }
    expect(within(dialog).queryByText(/^Flows (view|run|manage|trace)$/)).toBeNull();
    await expectNoAxeViolations(dialog);
  });

  it("keeps user navigation as a link and returns focus to the role menu trigger", async () => {
    show();
    const row = (await screen.findByText("Manager")).closest("article");
    if (!row) throw new Error("Role row missing");
    const users = within(row).getByRole("link", { name: "roles_view_users" });
    expect(users.getAttribute("href")).toBe("/admin/users?role_id=custom");

    const { trigger, menu } = openActions(row);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    expect(menu.getAttribute("role")).toBe("menu");
    await expectNoAxeViolations(document.body);
    fireEvent.keyDown(document.activeElement ?? menu, { key: "Escape" });
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });
});
