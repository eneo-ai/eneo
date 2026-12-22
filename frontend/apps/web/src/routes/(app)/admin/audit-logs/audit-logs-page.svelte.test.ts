import { EneoError } from "@eneo/eneo-js";
import { page, userEvent } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import "../../../../app.css";
import { m } from "$lib/paraglide/messages";

const audit = vi.hoisted(() => ({
  list: vi.fn(),
  requestExport: vi.fn(),
  exportStatus: vi.fn(),
  createAccessSession: vi.fn()
}));
const users = vi.hoisted(() => ({ list: vi.fn() }));
const goto = vi.hoisted(() => vi.fn());
const opened = vi.hoisted(() => ({ search: "" }));

vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({ audit, users, client: { baseUrl: "https://eneo.test" } })
}));
vi.mock("$app/navigation", () => ({
  goto,
  afterNavigate: vi.fn(),
  beforeNavigate: vi.fn(),
  replaceState: (url: string) => history.replaceState(history.state, "", url)
}));
vi.mock("$app/stores", async () => {
  const { readable } = await import("svelte/store");
  const page = readable<unknown>(undefined, (set) => {
    set({ url: new URL(`https://eneo.test/admin/audit-logs${opened.search}`) });
  });
  return { page };
});

import AuditLogsPage from "./+page.svelte";
import { getActionLabel } from "./audit-action-labels";

const log = {
  id: "log-1",
  tenant_id: "tenant-1",
  actor_id: "user-1",
  actor_type: "user",
  action: "user_created",
  entity_type: "user",
  entity_id: "user-2",
  timestamp: "2026-12-01T08:00:00Z",
  description: "Skapade användaren",
  metadata: {},
  outcome: "success",
  created_at: "2026-12-01T08:00:00Z",
  updated_at: "2026-12-01T08:00:00Z"
};
const noFilters = {
  from_date: undefined,
  to_date: undefined,
  actions: undefined,
  actor_id: undefined,
  search: undefined
};
const address = location.href;

function openPage(
  filters: object = noFilters,
  logs = [log],
  error: string | null = null,
  retentionPolicy: { retention_days: number } | null = { retention_days: 1 }
) {
  const data = {
    filters,
    logs,
    total_count: 250,
    page: 2,
    page_size: 100,
    total_pages: 3,
    hasSession: true,
    error,
    retentionPolicy
  };
  const { container, rerender } = render(AuditLogsPage, { data } as never);
  container.style.cssText =
    "position: relative; z-index: 10; display: flex; height: 100dvh; width: 100%;";
  return (change: object) => rerender({ data: { ...data, ...change } } as never);
}

const searchField = () => page.getByRole("textbox", { name: m.audit_search_placeholder_entity() });
const chip = (name: string) =>
  page.getByRole("button", { name: m.audit_remove_filter({ filter: name }) });
const searchChip = () => page.getByRole("button", { name: /faktura/ });
const exportButton = () =>
  page.getByRole("button", { name: m.audit_export_with_count({ count: 250 }) });
const press = (name: string) => page.getByRole("button", { name, exact: true }).first().click();

beforeEach(async () => {
  await page.viewport(1280, 900);
  audit.list.mockReset().mockResolvedValue({
    logs: [log],
    total_count: 250,
    page: 1,
    page_size: 100,
    total_pages: 3
  });
  audit.requestExport.mockReset().mockResolvedValue({ job_id: "job-1", status: "pending" });
  audit.exportStatus.mockReset().mockResolvedValue({ status: "processing", progress: 10 });
  audit.createAccessSession.mockReset().mockResolvedValue({});
  goto.mockReset().mockResolvedValue(undefined);
  opened.search = "";
});
afterEach(() => history.replaceState(history.state, "", address));

describe("the filters in use", () => {
  test("choices count once they are applied, for the list, the chips and the export", async () => {
    openPage();
    await userEvent.fill(searchField(), "faktura");
    await expect.element(searchChip()).not.toBeInTheDocument();

    // Paging stays in the list that is shown.
    await press(m.audit_next());
    expect(audit.list).toHaveBeenLastCalledWith({ page: 3, page_size: 100, ...noFilters });

    await press(m.audit_apply_filters());
    await expect.element(searchChip()).toBeVisible();
    const applied = { ...noFilters, search: "faktura" };
    expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...applied });

    await exportButton().click();
    expect(audit.requestExport).toHaveBeenCalledExactlyOnceWith({ ...applied, format: "csv" });
  });

  test("removing a chip shows the list without that filter", async () => {
    openPage();
    await userEvent.fill(searchField(), "faktura");
    await press(m.audit_apply_filters());
    await searchChip().click();
    await expect.element(searchChip()).not.toBeInTheDocument();
    expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...noFilters });
  });

  test("an action from an older address can be applied again and exported", async () => {
    opened.search = "?action=%20user_created";
    openPage({ ...noFilters, actions: ["user_created"] });
    await press(m.audit_apply_filters());
    await expect.element(exportButton()).toBeEnabled();
    await exportButton().click();
    const applied = { ...noFilters, actions: ["user_created"] };
    expect(audit.requestExport).toHaveBeenCalledExactlyOnceWith({ ...applied, format: "csv" });
  });

  test("the user in the address stays when another filter goes or is added", async () => {
    opened.search = "?actor_id=user-1&actions=user_created";
    const filters = { ...noFilters, actor_id: "user-1", actions: ["user_created"] };
    openPage(filters, [{ ...log, metadata: { actor: { email: "anna@example.com" } } }]);
    await chip(getActionLabel("user_created")).click();
    const onlyUser = { ...noFilters, actor_id: "user-1" };
    expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...onlyUser });

    await userEvent.fill(searchField(), "faktura");
    await press(m.audit_apply_filters());
    expect(audit.list).toHaveBeenLastCalledWith({
      page: 1,
      page_size: 100,
      ...onlyUser,
      search: "faktura"
    });
  });

  test("the chip names the user of the list, not one who is only chosen in the toolbar", async () => {
    users.list.mockResolvedValue({ items: [{ id: "user-2", email: "bo@example.com" }] });
    opened.search = "?actor_id=user-1";
    openPage({ ...noFilters, actor_id: "user-1" }, []);
    await press(m.audit_search_scope_aria({ scope: m.audit_search_scope_entity() }));
    await page.getByRole("option", { name: m.audit_search_scope_user() }).click();
    await userEvent.fill(
      page.getByRole("textbox", { name: m.audit_search_placeholder_user() }),
      "bo@"
    );
    await page.getByRole("option", { name: "bo@example.com" }).click();
    await expect.element(chip("user-1")).toBeVisible();

    // Taking the user off the list leaves the one who is chosen but not applied.
    await chip("user-1").click();
    await expect.element(chip("user-1")).not.toBeInTheDocument();
    expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...noFilters });

    await press(m.audit_apply_filters());
    await expect.element(chip("bo@example.com")).toBeVisible();
  });

  test("a cross leaves a search and a period that are chosen but not applied", async () => {
    const period = { from_date: "2026-11-01", to_date: "2026-11-11" };
    opened.search = "?search=faktura&from_date=2026-11-01&to_date=2026-11-11";
    openPage({ ...noFilters, ...period, search: "faktura" });
    await userEvent.fill(searchField(), "kontrakt");
    await press(m.audit_date_7d());

    await searchChip().click();
    await expect.element(searchChip()).not.toBeInTheDocument();
    await expect.element(searchField()).toHaveValue("kontrakt");
    await chip("2026-11-01 – 2026-11-10").click();
    await expect.element(chip("2026-11-01 – 2026-11-10")).not.toBeInTheDocument();
    expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...noFilters });
    await expect
      .element(page.getByRole("button", { name: m.audit_date_7d(), exact: true }))
      .toHaveAttribute("aria-pressed", "true");
  });

  test("a cross empties the field that held the filter", async () => {
    opened.search = "?search=faktura";
    openPage({ ...noFilters, search: "faktura" });
    await expect.element(searchField()).toHaveValue("faktura");
    await searchChip().click();
    await expect.element(searchField()).toHaveValue("");
  });

  test("a search on its way is not lost to the list it replaces", async () => {
    opened.search = "?search=faktura";
    openPage({ ...noFilters, search: "faktura" });
    let answer = () => {};
    const response = { logs: [log], total_count: 250, page: 1, page_size: 100, total_pages: 3 };
    audit.list.mockReturnValueOnce(
      new Promise((resolve) => (answer = () => resolve(response as never)))
    );
    await userEvent.fill(searchField(), "kontrakt");
    await press(m.audit_apply_filters());

    // Neither the old list's pager, its chip nor an export of it takes over.
    await expect.element(exportButton()).toBeDisabled();
    const next = page.getByRole("button", { name: m.audit_next(), exact: true }).first();
    await expect.element(next).toHaveAttribute("aria-disabled", "true");
    (next.element() as HTMLElement).click();
    await searchChip().click();
    expect(audit.list).toHaveBeenCalledOnce();

    answer();
    await expect.element(chip("kontrakt")).toBeVisible();
    await expect.element(searchField()).toHaveValue("kontrakt");
    await expect.element(exportButton()).toBeEnabled();
    await press(m.audit_next());
    const applied = { ...noFilters, search: "kontrakt" };
    expect(audit.list).toHaveBeenLastCalledWith({ page: 2, page_size: 100, ...applied });
  });

  test("the latest of two quick changes decides, also when it is answered first", async () => {
    opened.search = "?actions=user_created,user_deleted";
    openPage({ ...noFilters, actions: ["user_created", "user_deleted"] });
    const answer = { logs: [log], total_count: 250, page: 1, page_size: 100, total_pages: 3 };
    let answerFirst = (_: typeof answer) => {};
    audit.list.mockReturnValueOnce(new Promise((resolve) => (answerFirst = resolve)));

    await chip(getActionLabel("user_created")).click();
    await chip(getActionLabel("user_deleted")).click();
    expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...noFilters });
    await expect.element(chip(getActionLabel("user_deleted"))).not.toBeInTheDocument();

    answerFirst(answer);
    await new Promise((resolve) => setTimeout(resolve, 50));
    await expect.element(chip(getActionLabel("user_deleted"))).not.toBeInTheDocument();
  });
});

test("the address keeps the filters of the list when the server refuses new ones", async () => {
  openPage();
  await userEvent.fill(searchField(), "faktura");
  await press(m.audit_apply_filters());
  await expect.element(searchChip()).toBeVisible();
  const shown = location.search;
  expect(shown).toContain("search=faktura");

  audit.list.mockRejectedValueOnce(new EneoError("Too long", "SERVER", 422, 0));
  await userEvent.fill(searchField(), "kontrakt");
  await press(m.audit_apply_filters());
  await expect.element(exportButton()).toBeEnabled();
  await expect.element(searchChip()).toBeVisible();
  expect(location.search).toBe(shown);
});

test("a filter the server refuses can be taken away, and the log is shown", async () => {
  openPage({ ...noFilters, search: "ab" }, [], "refused");
  await expect.element(page.getByText(m.audit_error_loading())).toBeVisible();
  // Nothing is shown, so there is no list to export.
  await expect.element(exportButton()).toBeDisabled();
  await expect
    .element(page.getByRole("button", { name: m.audit_export_format_options() }))
    .toBeDisabled();
  await chip("ab").click();
  await expect.element(page.getByText(log.description)).toBeVisible();
  await expect.element(page.getByText(m.audit_error_loading())).not.toBeInTheDocument();
  await expect.element(exportButton()).toBeEnabled();
  expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...noFilters });
});

async function giveReason() {
  await page.getByLabelText(m.audit_access_reason_label()).click();
  await page.getByRole("option", { name: m.audit_reason_compliance_review() }).click();
  await userEvent.fill(
    page.getByRole("textbox", { name: m.audit_access_description_label() }),
    "Kontrollerar en faktura"
  );
  await press(m.audit_access_submit());
}

test("an export that runs when access ends goes on after a new reason", async () => {
  audit.exportStatus.mockRejectedValueOnce(new EneoError("Session ended", "SERVER", 401, 0));
  openPage();
  await exportButton().click();
  await giveReason();
  await expect.element(page.getByRole("progressbar")).toBeInTheDocument();
  await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(2);
  expect(audit.exportStatus).toHaveBeenLastCalledWith({ job_id: "job-1" });
  expect(audit.requestExport).toHaveBeenCalledOnce();
});

test("a retention period that cannot be read is neither guessed nor edited", async () => {
  const reload = openPage(noFilters, [log], null, null);

  await expect.element(page.getByText(m.audit_retention_unavailable())).toBeVisible();
  await expect.element(page.getByText(log.description)).toBeVisible();
  const edit = page.getByRole("button", { name: m.audit_retention_edit() });
  expect(edit.query()).toBeNull();

  await reload({ retentionPolicy: { retention_days: 2555 } });
  await edit.click();
  const period = page.getByRole("spinbutton", { name: m.audit_retention_period_label() });
  await expect.element(period).toHaveValue(2555);
});

describe("an export that is refused", () => {
  test("says so and can be tried again", async () => {
    audit.requestExport.mockRejectedValueOnce(new Error("offline"));
    openPage();
    await exportButton().click();
    await expect.element(page.getByRole("alert")).toHaveTextContent(m.audit_export_failed());
    await press(m.dismiss());
    await exportButton().click();
    await expect.element(page.getByRole("progressbar")).toBeInTheDocument();
  });

  test.each(["export", "list"])(
    "asks for a new reason when access has ended before the %s, and keeps the filters",
    async (request) => {
      const ended = new EneoError("Session ended", "SERVER", 401, 0);
      openPage();
      await userEvent.fill(searchField(), "faktura");
      if (request === "export") {
        await press(m.audit_apply_filters());
        await expect.element(searchChip()).toBeVisible();
        audit.requestExport.mockRejectedValueOnce(ended);
        await exportButton().click();
      } else {
        audit.list.mockRejectedValueOnce(ended);
        await press(m.audit_apply_filters());
      }

      await giveReason();
      await expect.element(exportButton()).toBeVisible();
      expect(goto).toHaveBeenCalledExactlyOnceWith(
        "/admin/audit-logs?page=1&page_size=100&search=faktura",
        { invalidateAll: true }
      );
    }
  );
});
