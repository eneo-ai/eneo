import { EneoError } from "@eneo/eneo-js";
import { resetLocalTimeZone, setLocalTimeZone } from "@internationalized/date";
import { page, userEvent } from "@vitest/browser/context";
import { tick } from "svelte";
import { render } from "vitest-browser-svelte";
import { afterEach, beforeEach, describe, expect, onTestFinished, test, vi } from "vitest";
import "../../../../app.css";
import { m } from "$lib/paraglide/messages";

const audit = vi.hoisted(() => ({
  list: vi.fn(),
  requestExport: vi.fn(),
  exportStatus: vi.fn(),
  cancelExport: vi.fn(),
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
  const { container, rerender, unmount } = render(AuditLogsPage, { data } as never);
  container.style.cssText =
    "position: relative; z-index: 10; display: flex; height: 100dvh; width: 100%;";
  return {
    reload: (change: object) => rerender({ data: { ...data, ...change } } as never),
    leave: unmount
  };
}

const accessHasEnded = () => new EneoError("Session ended", "SERVER", 401, 0);
const refused = (status: number) => new EneoError("Refused", "SERVER", status, 0);

/** An answer that arrives when the test says so. */
function later() {
  let resolve = (_: object) => {};
  let reject = (_: Error) => {};
  const answer = new Promise<object>((yes, no) => ([resolve, reject] = [yes, no]));
  return { answer, resolve, reject };
}
const settled = () => new Promise((resolve) => setTimeout(resolve, 50));

/** The clicks on links, which would take the test away from its page. */
function downloads() {
  const clicks = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  onTestFinished(() => clicks.mockRestore());
  return clicks.mock;
}

const searchField = () => page.getByRole("textbox", { name: m.audit_search_placeholder_entity() });
const userField = () => page.getByRole("textbox", { name: m.audit_search_placeholder_user() });
async function searchUsers(text: string) {
  await press(m.audit_search_scope_aria({ scope: m.audit_search_scope_entity() }));
  await page.getByRole("option", { name: m.audit_search_scope_user() }).click();
  await userEvent.fill(userField(), text);
}
const chip = (name: string) =>
  page.getByRole("button", { name: m.audit_remove_filter({ filter: name }) });
const searchChip = () => page.getByRole("button", { name: /faktura/ });
const exportButton = () =>
  page.getByRole("button", { name: m.audit_export_with_count({ count: 250 }) });
const applyButton = () => page.getByRole("button", { name: m.audit_apply_filters(), exact: true });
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
  audit.cancelExport.mockReset().mockResolvedValue({});
  audit.createAccessSession.mockReset().mockResolvedValue({});
  users.list.mockReset().mockResolvedValue({ items: [] });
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

  test("a text that turns into a search for a user names nobody yet", async () => {
    users.list.mockReturnValue(later().answer);
    opened.search = "?actor_id=user-1";
    openPage({ ...noFilters, actor_id: "user-1" });
    await userEvent.fill(searchField(), "faktura");
    await press(m.audit_search_scope_aria({ scope: m.audit_search_scope_entity() }));
    await page.getByRole("option", { name: m.audit_search_scope_user() }).click();
    await press(m.audit_apply_filters());

    expect(audit.list).toHaveBeenCalledExactlyOnceWith({ page: 1, page_size: 100, ...noFilters });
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
    await searchUsers("bo@");
    await page.getByRole("option", { name: "bo@example.com" }).click();
    await expect.element(chip("user-1")).toBeVisible();

    // Taking the user off the list leaves the one who is chosen but not applied.
    await chip("user-1").click();
    await expect.element(chip("user-1")).not.toBeInTheDocument();
    expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...noFilters });

    await press(m.audit_apply_filters());
    await expect.element(chip("bo@example.com")).toBeVisible();
  });

  test.each([
    ["cleared", () => press(m.audit_search_clear())],
    ["changed", () => userEvent.fill(userField(), "anna@")]
  ])("a user whose address is %s in the search is no longer chosen", async (_how, letGo) => {
    users.list
      .mockResolvedValueOnce({ items: [{ id: "user-2", email: "bo@example.com" }] })
      .mockReturnValue(later().answer);
    openPage();
    await searchUsers("bo@");
    await page.getByRole("option", { name: "bo@example.com" }).click();
    await press(m.audit_apply_filters());
    await expect.element(chip("bo@example.com")).toBeVisible();
    expect(location.search).toContain("actor_id=user-2");

    // The list, and so the export, stays as it is until the filters are applied.
    await letGo();
    await expect.element(chip("bo@example.com")).toBeVisible();

    await press(m.audit_apply_filters());
    await expect.element(chip("bo@example.com")).not.toBeInTheDocument();
    expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...noFilters });
    expect(location.search).not.toContain("actor_id");
    await exportButton().click();
    expect(audit.requestExport).toHaveBeenCalledExactlyOnceWith({ ...noFilters, format: "csv" });
  });

  test("users are suggested for the text in the field, never for an earlier one", async () => {
    const lookup = later();
    users.list.mockReturnValueOnce(lookup.answer);
    openPage();
    await searchUsers("bo@");
    await expect.poll(() => users.list.mock.calls.length).toBe(1);
    await press(m.audit_search_clear());
    lookup.resolve({ items: [{ id: "user-2", email: "bo@example.com" }] });
    await settled();
    expect(page.getByRole("option", { name: "bo@example.com" }).query()).toBeNull();

    // Too short again before the lookup has started
    const field = userField().element() as HTMLInputElement;
    for (const text of ["bo@", "bo"]) {
      field.value = text;
      field.dispatchEvent(new InputEvent("input", { bubbles: true }));
    }
    await new Promise((resolve) => setTimeout(resolve, 350));
    expect(users.list).toHaveBeenCalledOnce();
  });

  test("a suggestion goes as soon as the text no longer fits it", async () => {
    const bo = page.getByRole("option", { name: "bo@example.com" });
    users.list
      .mockResolvedValueOnce({ items: [{ id: "user-2", email: "bo@example.com" }] })
      .mockReturnValue(later().answer);
    openPage();
    await searchUsers("BO@");
    await expect.element(bo).toBeVisible();

    await userEvent.fill(userField(), "bo@ex");
    await expect.element(bo).toBeVisible();
    await userEvent.fill(userField(), "anna@");
    await expect.element(bo).not.toBeInTheDocument();
  });

  test.each([
    ["nobody", "before", "a click"],
    ["nobody", "after", "a click"],
    ["nobody", "before", "the keyboard"],
    ["nobody", "after", "the keyboard"],
    ["a user", "before", "a click"],
    ["a user", "after", "a click"],
    ["a user", "before", "the keyboard"],
    ["a user", "after", "the keyboard"]
  ])("a search finding %s %s leaving via %s keeps filters clear", async (found, when, how) => {
    const bo = { id: "user-2", email: "bo@example.com" };
    const lookup = later();
    const results = { items: found === "nobody" ? [] : [bo] };
    users.list.mockReturnValueOnce(lookup.answer);
    openPage();
    await searchUsers("bo@");
    await expect.poll(() => users.list.mock.calls.length).toBe(1);
    // It lies over the other filters and the button that applies them.
    const answer =
      found === "nobody"
        ? page.getByText(m.audit_no_users_found())
        : page.getByRole("option", { name: bo.email });
    if (when === "before") {
      lookup.resolve(results);
      await expect.element(answer).toBeVisible();
    }

    if (how === "a click") await page.getByText(log.description).click();
    else applyButton().element().focus();
    if (when === "after") {
      lookup.resolve(results);
      await lookup.answer;
      await tick();
      expect(answer.query()).toBeNull();
    }
    await expect.element(answer).not.toBeInTheDocument();
    await press(m.audit_apply_filters());
    expect(audit.list).toHaveBeenCalledExactlyOnceWith({ page: 1, page_size: 100, ...noFilters });

    await userField().click();
    await expect.element(answer).toBeVisible();
    expect(users.list).toHaveBeenCalledOnce();
  });

  test("returning to the field before the answer arrives shows the suggestions", async () => {
    const lookup = later();
    users.list.mockReturnValueOnce(lookup.answer);
    openPage();
    await searchUsers("bo@");
    await expect.poll(() => users.list.mock.calls.length).toBe(1);
    applyButton().element().focus();
    await userField().click();

    lookup.resolve({ items: [{ id: "user-2", email: "bo@example.com" }] });
    await expect.element(page.getByRole("option", { name: "bo@example.com" })).toBeVisible();
    expect(users.list).toHaveBeenCalledOnce();
  });

  test("the list, the export and the address hold the same day", async () => {
    setLocalTimeZone("Europe/Stockholm");
    onTestFinished(resetLocalTimeZone);
    const files = downloads();
    audit.exportStatus.mockResolvedValue({ status: "completed", signed_download_url: "/file" });
    opened.search = "?from_date=2026-12-22&to_date=2026-12-23";
    openPage({ ...noFilters, from_date: "2026-12-22", to_date: "2026-12-23" });
    await expect.element(chip("2026-12-22 – 2026-12-22")).toBeVisible();

    await press(m.audit_next());
    const day = {
      ...noFilters,
      from_date: "2026-12-21T23:00:00.000Z",
      to_date: "2026-12-22T22:59:59.999999Z"
    };
    expect(audit.list).toHaveBeenLastCalledWith({ page: 3, page_size: 100, ...day });
    await expect
      .poll(() => location.search)
      .toBe("?page=3&page_size=100&from_date=2026-12-22&to_date=2026-12-23");

    await exportButton().click();
    expect(audit.requestExport).toHaveBeenCalledExactlyOnceWith({ ...day, format: "csv" });
    await expect.poll(() => files.calls.length).toBe(1);
    const [link] = files.contexts as HTMLAnchorElement[];
    expect(link.download).toBe("audit_logs_2026-12-22_to_2026-12-22.csv");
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

test("a search takes no more characters than the server does", async () => {
  openPage();
  await userEvent.fill(searchField(), "a".repeat(101));
  await press(m.audit_apply_filters());
  expect(audit.list).toHaveBeenLastCalledWith({
    page: 1,
    page_size: 100,
    ...noFilters,
    search: "a".repeat(100)
  });
});

test("a search that the server finds too short is not sent", async () => {
  openPage();
  await userEvent.fill(searchField(), "🔎a"); // two characters, though JavaScript counts three
  await press(m.audit_apply_filters());
  await expect.poll(() => audit.list.mock.calls.length).toBe(1);
  expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...noFilters });
});

test("nor does an e-mail address that becomes a search", async () => {
  const email = `${"a".repeat(90)}@example.com`;
  users.list.mockResolvedValue({ items: [{ id: "user-1", email }] });
  openPage();
  await searchUsers("aaa");
  await page.getByRole("option", { name: email }).click();
  await press(m.audit_search_scope_aria({ scope: m.audit_search_scope_user() }));
  await page.getByRole("option", { name: m.audit_search_scope_entity() }).click();
  await press(m.audit_apply_filters());
  const search = email.slice(0, 100);
  await expect.element(searchField()).toHaveValue(search);
  expect(audit.list).toHaveBeenLastCalledWith({ page: 1, page_size: 100, ...noFilters, search });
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
  audit.exportStatus.mockRejectedValueOnce(accessHasEnded());
  openPage();
  await exportButton().click();
  await giveReason();
  await expect.element(page.getByRole("progressbar")).toBeInTheDocument();
  await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(2);
  expect(audit.exportStatus).toHaveBeenLastCalledWith({ job_id: "job-1" });
  expect(audit.requestExport).toHaveBeenCalledOnce();
});

test("a retention period that cannot be read is neither guessed nor edited", async () => {
  const { reload } = openPage(noFilters, [log], null, null);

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
      openPage();
      await userEvent.fill(searchField(), "faktura");
      if (request === "export") {
        await press(m.audit_apply_filters());
        await expect.element(searchChip()).toBeVisible();
        audit.requestExport.mockRejectedValueOnce(accessHasEnded());
        await exportButton().click();
      } else {
        audit.list.mockRejectedValueOnce(accessHasEnded());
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

describe("access that ends while the log is open", () => {
  const heading = () => page.getByRole("heading", { name: m.audit_access_ended_title() });
  const said = () => page.getByRole("status").element().textContent;

  test("opens with the list that was asked for before it, which does not end it again", async () => {
    const [status, list] = [later(), later()];
    audit.exportStatus.mockReturnValueOnce(status.answer);
    audit.list.mockReturnValueOnce(list.answer);
    openPage();
    await exportButton().click();
    await press(m.audit_next());
    status.reject(accessHasEnded());
    await giveReason();
    await expect.element(page.getByRole("progressbar")).toBeInTheDocument();
    expect(goto).toHaveBeenCalledExactlyOnceWith("/admin/audit-logs?page=3&page_size=100", {
      invalidateAll: true
    });

    list.reject(accessHasEnded());
    await settled();
    expect(heading().query()).toBeNull();
    const next = page.getByRole("button", { name: m.audit_next(), exact: true }).first();
    await expect.element(next).toBeEnabled();
  });

  test("is not ended again by an export that was asked for before it", async () => {
    const job = later();
    audit.requestExport.mockReturnValueOnce(job.answer);
    audit.list.mockRejectedValueOnce(accessHasEnded());
    openPage();
    await exportButton().click();
    await press(m.audit_next());
    await giveReason();
    await expect.element(heading()).not.toBeInTheDocument();

    job.reject(accessHasEnded());
    await expect.element(page.getByRole("alert")).toBeVisible();
    expect(heading().query()).toBeNull();
    await press(m.dismiss());
    await expect.element(exportButton()).toBeEnabled();
  });

  test("lets an export that was on its way go on after a new reason", async () => {
    const job = later();
    audit.requestExport.mockReturnValueOnce(job.answer);
    audit.list.mockRejectedValueOnce(accessHasEnded());
    openPage();
    await exportButton().click();
    await press(m.audit_next());
    await expect.element(heading()).toBeVisible();

    job.resolve({ job_id: "job-1" });
    await settled();
    expect(audit.exportStatus).not.toHaveBeenCalled();
    await giveReason();
    await expect.element(page.getByRole("progressbar")).toBeInTheDocument();
    expect(audit.exportStatus).toHaveBeenCalledExactlyOnceWith({ job_id: "job-1" });
  });

  test("cancels an export that was being cancelled, and does not download it", async () => {
    const files = downloads();
    audit.cancelExport.mockRejectedValueOnce(accessHasEnded());
    openPage();
    await exportButton().click();
    await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(1);
    audit.exportStatus.mockResolvedValue({ status: "completed", signed_download_url: "/file" });
    await press(m.audit_cancel());
    await giveReason();

    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.audit_export_cancel_accepted());
    expect(audit.cancelExport.mock.calls).toEqual([[{ job_id: "job-1" }], [{ job_id: "job-1" }]]);
    expect(files.calls).toHaveLength(0);
  });

  test.each(["before there is a new reason", "while the log opens again", "after that"])(
    "cancels an export that has no id yet once, when it gets one %s",
    async (moment) => {
      const [job, opened, cancelled] = [later(), later(), later()];
      audit.requestExport.mockReturnValueOnce(job.answer);
      audit.list.mockRejectedValueOnce(accessHasEnded());
      audit.cancelExport.mockReturnValueOnce(cancelled.answer);
      goto.mockReturnValueOnce(opened.answer);
      const getsId = async (at: string) => {
        if (at !== moment) return;
        job.resolve({ job_id: "job-1" });
        await settled();
      };
      openPage();
      await exportButton().click();
      await press(m.audit_cancel());
      await press(m.audit_next());
      await expect.element(heading()).toBeVisible();

      await getsId("before there is a new reason");
      await giveReason();
      await expect.poll(() => goto.mock.calls.length).toBe(1);
      await getsId("while the log opens again");
      opened.resolve({});
      await expect.element(heading()).not.toBeInTheDocument();
      await getsId("after that");

      cancelled.resolve({});
      await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(m.audit_export_cancel_accepted());
      expect(audit.cancelExport).toHaveBeenCalledExactlyOnceWith({ job_id: "job-1" });
    }
  );

  test("leaves the answer to a cancellation that was sent before it", async () => {
    const cancelled = later();
    audit.cancelExport.mockReturnValueOnce(cancelled.answer);
    audit.list.mockRejectedValueOnce(accessHasEnded());
    openPage();
    await exportButton().click();
    await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(1);
    await press(m.audit_cancel());
    await expect.poll(() => audit.cancelExport.mock.calls.length).toBe(1);
    await press(m.audit_next());
    await expect.element(heading()).toBeVisible();

    cancelled.resolve({});
    await settled();
    // It has stopped by now, so another one would be told that it was over.
    audit.cancelExport.mockRejectedValue(refused(400));
    await giveReason();
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.audit_export_cancel_accepted());
    expect(audit.cancelExport).toHaveBeenCalledOnce();
  });

  test("leaves whoever gives a new reason in the log", async () => {
    audit.list.mockRejectedValueOnce(accessHasEnded());
    openPage();
    await press(m.audit_next());
    await giveReason();
    await expect.element(page.getByRole("region", { name: m.audit_logs() })).toHaveFocus();
  });

  test("leaves whoever worked in the log at the form", async () => {
    openPage();
    audit.list.mockRejectedValueOnce(accessHasEnded());
    (page.getByRole("button", { name: m.audit_apply_filters() }).element() as HTMLElement).focus();
    await userEvent.keyboard("{Enter}");

    await expect.element(heading()).toHaveFocus();
    expect(said()).toBe("");
    await userEvent.keyboard("{Tab}");
    await expect.element(page.getByLabelText(m.audit_access_reason_label())).toHaveFocus();
  });

  test("is told to anyone elsewhere, who stays there", async () => {
    const elsewhere = document.body.appendChild(document.createElement("button"));
    onTestFinished(() => elsewhere.remove());
    const status = later();
    audit.exportStatus.mockReturnValueOnce(status.answer);
    openPage();
    await exportButton().click();
    elsewhere.focus();
    status.reject(accessHasEnded());

    await expect.element(heading()).toBeVisible();
    expect(said()).toBe(m.audit_access_ended_title());
    expect(document.activeElement).toBe(elsewhere);

    await giveReason();
    await expect.element(heading()).not.toBeInTheDocument();
    expect(said()).toBe("");
  });
});

describe("an export that is over", () => {
  const completed = { status: "completed", progress: 100, signed_download_url: "/file" };

  test("stays cancelled when an earlier question about it is answered", async () => {
    const files = downloads();
    const status = later();
    audit.exportStatus.mockReturnValueOnce(status.answer);
    openPage();
    await exportButton().click();
    await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(1);
    await press(m.audit_cancel());
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.audit_export_cancel_accepted());

    status.resolve(completed);
    await settled();
    expect(files.calls).toHaveLength(0);
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.audit_export_cancel_accepted());
  });

  test("is cancelled before it has an id, once it gets one", async () => {
    const job = later();
    audit.requestExport.mockReturnValueOnce(job.answer);
    openPage();
    await exportButton().click();
    await press(m.audit_cancel());
    await expect.element(page.getByRole("status")).toHaveTextContent(m.audit_export_cancelling());
    await expect.element(page.getByText(m.audit_export_cancelling()).last()).toBeVisible();
    await press(m.audit_cancel());
    expect(audit.cancelExport).not.toHaveBeenCalled();

    job.resolve({ job_id: "job-1" });
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.audit_export_cancel_accepted());
    expect(audit.cancelExport).toHaveBeenCalledExactlyOnceWith({ job_id: "job-1" });
    expect(audit.exportStatus).not.toHaveBeenCalled();
  });

  test.each([400, 404])(
    "is not downloaded when it was over (%i) before it was cancelled",
    async (status) => {
      const files = downloads();
      audit.exportStatus.mockReturnValueOnce(later().answer).mockResolvedValue(completed);
      openPage();
      await exportButton().click();
      await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(1);
      audit.cancelExport.mockRejectedValueOnce(refused(status));
      await press(m.audit_cancel());

      await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(m.audit_export_cancel_too_late());
      await settled();
      expect(files.calls).toHaveLength(0);
      expect(audit.exportStatus).toHaveBeenCalledOnce();
    }
  );

  test.each(["before", "after"])(
    "is not downloaded when it ends after a cancellation that failed, asked %s it has an id",
    async (when) => {
      const files = downloads();
      const job = later();
      audit.requestExport.mockReturnValueOnce(job.answer);
      audit.cancelExport.mockRejectedValueOnce(refused(503));
      openPage();
      await exportButton().click();
      if (when === "after") {
        audit.exportStatus.mockReturnValueOnce(later().answer);
        job.resolve({ job_id: "job-1" });
        await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(1);
      }
      audit.exportStatus.mockResolvedValue(completed);
      await press(m.audit_cancel());
      job.resolve({ job_id: "job-1" });
      await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(m.audit_export_cancel_too_late());
      await settled();
      expect(files.calls).toHaveLength(0);

      // The next one is wanted.
      await press(m.dismiss());
      await exportButton().click();
      await expect.poll(() => files.calls.length).toBe(1);
    }
  );

  test("can be cancelled again at once when the first attempt failed", async () => {
    const files = downloads();
    const status = later();
    audit.exportStatus.mockReturnValueOnce(later().answer).mockReturnValueOnce(status.answer);
    audit.cancelExport.mockRejectedValueOnce(refused(503));
    openPage();
    await exportButton().click();
    await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(1);
    await press(m.audit_cancel());
    await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(2);
    await press(m.audit_cancel());
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.audit_export_cancel_accepted());

    status.resolve(completed);
    await settled();
    expect(audit.cancelExport).toHaveBeenCalledTimes(2);
    expect(files.calls).toHaveLength(0);
  });

  test.each([0, 503])("is still followed when a question about it fails (%i)", async (status) => {
    const files = downloads();
    audit.exportStatus.mockRejectedValueOnce(refused(status)).mockResolvedValue(completed);
    openPage();
    await exportButton().click();
    const progress = page.getByRole("progressbar", { name: m.audit_export_status_error() });
    await expect.element(progress).toBeInTheDocument();
    expect(page.getByRole("alert").query()).toBeNull();

    await expect.poll(() => files.calls.length, { timeout: 5000 }).toBe(1);
    await expect.element(exportButton()).toBeEnabled();
  });

  test.each([403, 404])("is let go when the server will not tell about it (%i)", async (status) => {
    audit.exportStatus.mockRejectedValue(refused(status));
    openPage();
    await exportButton().click();
    await expect.element(page.getByRole("alert")).toHaveTextContent(m.audit_export_status_error());
    expect(page.getByRole("progressbar").query()).toBeNull();
    expect(audit.exportStatus).toHaveBeenCalledOnce();
  });

  test("says so when it never began, also after it was cancelled", async () => {
    const job = later();
    audit.requestExport.mockReturnValueOnce(job.answer);
    openPage();
    await exportButton().click();
    await press(m.audit_cancel());
    job.reject(new Error("offline"));
    await expect.element(page.getByRole("alert")).toHaveTextContent(m.audit_export_failed());
    expect(audit.cancelExport).not.toHaveBeenCalled();
    await press(m.dismiss());
    await expect.element(exportButton()).toBeEnabled();
  });

  test("leaves the next one alone, which can be cancelled", async () => {
    const files = downloads();
    audit.requestExport.mockResolvedValueOnce({ job_id: "job-1" });
    audit.exportStatus.mockResolvedValueOnce(completed);
    openPage();
    await exportButton().click();
    await expect.poll(() => files.calls.length).toBe(1);

    audit.requestExport.mockResolvedValueOnce({ job_id: "job-2" });
    await exportButton().click();
    await expect.element(page.getByRole("progressbar")).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 1100));
    await press(m.audit_cancel());
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.audit_export_cancel_accepted());
    expect(audit.cancelExport).toHaveBeenCalledExactlyOnceWith({ job_id: "job-2" });
  });
});

describe("the export's buttons, progress and result, which replace each other", () => {
  const exports = () => page.getByRole("group", { name: m.audit_export_area() });
  async function pressEnter(name: string) {
    const button = page.getByRole("button", { name, exact: true });
    await expect.element(button).toBeEnabled();
    (button.element() as HTMLElement).focus();
    await userEvent.keyboard("{Enter}");
  }

  test("keep the place of whoever uses the keyboard there", async () => {
    openPage();
    await pressEnter(m.audit_export_with_count({ count: 250 }));
    await expect.element(page.getByRole("progressbar")).toBeInTheDocument();
    await expect.element(exports()).toHaveFocus();

    await userEvent.keyboard("{Tab}{Enter}");
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(m.audit_export_cancel_accepted());
    await expect.element(exports()).toHaveFocus();

    await userEvent.keyboard("{Tab}{Enter}");
    await expect.element(exportButton()).toBeVisible();
    await expect.element(exports()).toHaveFocus();
  });

  test("keep it for an export started from the menu", async () => {
    openPage();
    await pressEnter(m.audit_export_format_options());
    await page.getByRole("menuitem", { name: m.audit_download_json() }).click();
    await expect.element(page.getByRole("progressbar")).toBeInTheDocument();
    await expect.element(exports()).toHaveFocus();
  });

  test("leave anyone elsewhere alone when the export ends by itself", async () => {
    const status = later();
    audit.exportStatus.mockReturnValueOnce(status.answer);
    openPage();
    await exportButton().click();
    (searchField().element() as HTMLElement).focus();
    status.resolve({ status: "failed", progress: 40, error_message: "Disken är full" });
    await expect.element(page.getByRole("alert")).toHaveTextContent("Disken är full");
    await settled();
    await expect.element(searchField()).toHaveFocus();
  });
});

describe("an answer that arrives after the page was left", () => {
  test.each(["shown", "refused"])("a list that is %s does not touch the address", async (how) => {
    const list = later();
    audit.list.mockReturnValueOnce(list.answer);
    const { leave } = openPage();
    await press(m.audit_next());
    leave();
    history.replaceState(history.state, "", "/spaces");
    if (how === "shown") list.resolve({ logs: [log], page: 3 });
    else list.reject(accessHasEnded());
    await settled();
    expect(location.pathname).toBe("/spaces");
  });

  test("a reason does not open the log again", async () => {
    const access = later();
    audit.createAccessSession.mockReturnValueOnce(access.answer);
    audit.list.mockRejectedValueOnce(accessHasEnded());
    const { leave } = openPage();
    await press(m.audit_next());
    await giveReason();
    leave();
    access.resolve({});
    await settled();
    expect(goto).not.toHaveBeenCalled();
  });

  test("an export is neither followed nor downloaded", async () => {
    const files = downloads();
    const job = later();
    audit.requestExport.mockReturnValueOnce(job.answer);
    const first = openPage();
    await exportButton().click();
    first.leave();
    job.resolve({ job_id: "job-1" });
    await settled();
    expect(audit.exportStatus).not.toHaveBeenCalled();
    // It goes on without the page, as one that has an id does
    expect(audit.cancelExport).not.toHaveBeenCalled();

    const status = later();
    audit.exportStatus.mockReturnValueOnce(status.answer);
    const second = openPage();
    await exportButton().click();
    await expect.poll(() => audit.exportStatus.mock.calls.length).toBe(1);
    second.leave();
    status.resolve({ status: "completed", signed_download_url: "/file" });
    await settled();
    expect(files.calls).toHaveLength(0);
  });

  test("an export that was cancelled before it had an id does not go on", async () => {
    const job = later();
    audit.requestExport.mockReturnValueOnce(job.answer);
    const { leave } = openPage();
    await exportButton().click();
    await press(m.audit_cancel());
    leave();
    job.resolve({ job_id: "job-1" });
    await expect.poll(() => audit.cancelExport.mock.calls).toEqual([[{ job_id: "job-1" }]]);
  });
});
