/* eslint-disable eneo/no-raw-color -- fixtures use literal widget colours */
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { EneoError, type Assistant, type Eneo, type Widget } from "@eneo/eneo-js";
import { describe, expect, test, vi } from "vitest";
import { beforeNavigate } from "$app/navigation";
import "../../../../app.css";

vi.mock("$app/navigation", () => ({
  afterNavigate: vi.fn(),
  beforeNavigate: vi.fn(),
  goto: vi.fn(),
  invalidate: vi.fn(),
  invalidateAll: vi.fn(),
  onNavigate: vi.fn(),
  preloadData: vi.fn(),
  pushState: vi.fn(),
  replaceState: vi.fn()
}));
vi.mock("$app/state", () => ({
  page: { url: new URL("http://localhost/spaces/s1/assistants/a1/widget"), state: {} }
}));
vi.mock("$lib/paraglide/messages", () => {
  const message = (key: string | symbol) => (params?: Record<string, string>) =>
    params ? `${String(key)}(${Object.values(params).join("|")})` : String(key);
  // The persona's avatar upload imports the module namespace (`import * as m`),
  // so the messages it reads are named exports here, beside `m`.
  const avatarUploadKeys = [
    "avatar_current",
    "avatar_invalid_type",
    "avatar_too_large",
    "avatar_upload",
    "avatar_uploading",
    "close",
    "delete",
    "download",
    "upload_avatar_alt",
    "upload_avatar_preview_alt",
    "upload_view_avatar"
  ];
  return {
    ...Object.fromEntries(avatarUploadKeys.map((key) => [key, message(key)])),
    m: new Proxy<Record<string, (params?: Record<string, string>) => string>>(
      {},
      { get: (_target, key) => message(key) }
    )
  };
});
vi.mock("$lib/paraglide/runtime", () => ({
  getLocale: () => "sv",
  localizeHref: (href: string) => href
}));

const icons = vi.hoisted(() => ({
  upload: vi.fn<() => Promise<{ id: string }>>(),
  delete: vi.fn(async () => {}),
  url: () => "data:image/png;base64,AA=="
}));
vi.mock("$lib/core/Eneo", () => ({ getEneo: () => ({ icons }) }));

import { accessReview, reviewedWidget as widget } from "./widgetReviewFixture";
import WidgetEditor from "./WidgetEditor.svelte";

function renderEditor(
  current: Widget,
  assistant: Partial<Assistant> = {},
  widgets: Record<string, unknown> = {},
  editor?: { requireAdmin: boolean }
) {
  const update = vi.fn(async ({ update: patch }: { update: Partial<Widget> }) => ({
    ...current,
    ...patch
  }));
  const usage = vi.fn(() => new Promise(() => {}));
  const eneo = {
    widgets: {
      update,
      previewToken: vi.fn(() => new Promise(() => {})),
      usage,
      ...widgets
    }
  } as unknown as Eneo;
  render(WidgetEditor, {
    onReloaded: vi.fn(),
    widget: current,
    assistant: {
      id: "a1",
      published: true,
      mcp_servers: [],
      ...assistant
    } as unknown as Assistant,
    eneo,
    isAdmin: !editor,
    policy: editor
      ? {
          require_admin_approval: editor.requireAdmin,
          require_access_approval: false,
          allow_external_tools: true,
          allow_web_search: true,
          max_daily_token_budget: 500000,
          allow_bot_protection_none: false,
          min_retention_days: 0,
          max_retention_days: 365
        }
      : null,
    release: null
  });
  return { update, usage };
}

const click = (locator: { element: () => Element }) => (locator.element() as HTMLElement).click();

function leavingAsks(): boolean {
  const leave = vi.mocked(beforeNavigate).mock.lastCall![0];
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  try {
    leave({ cancel: vi.fn() } as unknown as Parameters<typeof leave>[0]);
    return confirm.mock.calls.length > 0;
  } finally {
    confirm.mockRestore();
  }
}

describe("WidgetEditor", () => {
  test.each([
    ["draft", false, true],
    ["draft", true, false],
    ["paused", false, true],
    ["paused", true, false],
    ["paused_by_admin", false, false]
  ] as const)(
    "editor publishing %s with admin requirement %s",
    async (status, requireAdmin, enabled) => {
      const previewToken = vi.fn(() => new Promise(() => {}));
      renderEditor(widget({ status }), {}, { previewToken }, { requireAdmin });
      const button = page.getByRole("button", {
        name: status === "draft" ? "widget_admin_activate" : "widget_admin_resume"
      });
      expect(page.getByRole("button", { name: "widget_admin_archive" }).query()).toBeNull();
      if (enabled) {
        await userEvent.click(button);
        await expect
          .element(page.getByRole("button", { name: "widget_admin_review_confirm" }))
          .toBeVisible();
      } else {
        await expect.element(button).toHaveAttribute("aria-disabled", "true");
        if (status === "paused_by_admin") {
          await expect.element(page.getByText("widget_admin_status_paused_by_admin")).toBeVisible();
          expect(previewToken).not.toHaveBeenCalled();
        }
      }
    }
  );

  test.each([false, true])("live rules follow the admin requirement %s", async (requireAdmin) => {
    renderEditor(widget({ status: "active" }), {}, {}, { requireAdmin });
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_rules/ }));
    const origins = page.getByLabelText("widget_admin_allowed_origins", { exact: true });
    if (requireAdmin) await expect.element(origins).toBeDisabled();
    else await expect.element(origins).toBeEnabled();
  });

  test("a valid edit blocks resuming until the new version is saved and reviewed", async () => {
    const current = widget({ status: "paused", revision: 5 });
    const origin = "https://ny.kommun.se";
    const saved = {
      ...current,
      revision: 6,
      allowed_origins: [origin],
      access_review: { ...accessReview(), allowed_origins: [origin], fingerprint: "new" }
    };
    let complete!: (saved: Widget) => void;
    const update = vi.fn(
      () =>
        new Promise<Widget>((resolve) => {
          complete = resolve;
        })
    );
    const activate = vi.fn(async () => ({ ...saved, status: "active" as const }));
    renderEditor(current, {}, { update, activate });
    const resume = page.getByRole("button", { name: "widget_admin_resume" });
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_rules/ }));
    await userEvent.fill(
      page.getByLabelText("widget_admin_allowed_origins", { exact: true }),
      origin
    );
    await expect.element(resume).toBeDisabled();
    await userEvent.tab();
    await vi.waitFor(() => expect(update).toHaveBeenCalledOnce(), { timeout: 2500 });
    await expect.element(resume).toBeDisabled();
    complete(saved);
    await expect.element(resume).toBeEnabled();
    await userEvent.click(resume);
    await expect.element(page.getByRole("alertdialog").getByText(origin)).toBeVisible();
    await userEvent.click(page.getByRole("button", { name: "widget_admin_review_confirm" }));
    await vi.waitFor(() =>
      expect(activate).toHaveBeenCalledWith({
        id: current.id,
        revision: 6,
        access_fingerprint: "new"
      })
    );
  });

  test("invalid origins keep publication disabled even after leaving the field", async () => {
    const activate = vi.fn();
    renderEditor(widget({ status: "paused" }), {}, { activate });
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_rules/ }));
    await userEvent.fill(
      page.getByLabelText("widget_admin_allowed_origins", { exact: true }),
      "invalid"
    );
    await userEvent.tab();
    await expect.element(page.getByRole("button", { name: "widget_admin_resume" })).toBeDisabled();
    expect(activate).not.toHaveBeenCalled();
  });

  test.each(["widget_policy_violation", "widget_serving_blocked"])(
    "%s switches the review to reload without retrying",
    async (code) => {
      const current = widget({ status: "paused" });
      const get = vi.fn(async () => ({
        ...current,
        activation_blockers: ["target_not_published"]
      }));
      const activate = vi.fn().mockRejectedValue(
        new EneoError("changed", "RESPONSE", 400, 0, {
          detail: {
            code,
            blockers: ["target_not_published"],
            violations: ["daily_token_budget_exceeds_policy"]
          }
        })
      );
      renderEditor(current, {}, { activate, get });
      await userEvent.click(page.getByRole("button", { name: "widget_admin_resume" }));
      await userEvent.click(page.getByRole("button", { name: "widget_admin_review_confirm" }));
      await expect
        .element(
          page
            .getByRole("alertdialog")
            .getByText(/widget_admin_error_(policy_violation|serving_blocked)/)
        )
        .toHaveFocus();
      await userEvent.click(page.getByRole("button", { name: "widget_admin_review_reload" }));
      await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(2));
      expect(activate).toHaveBeenCalledOnce();
    }
  );

  test("returns focus to the editor action after a click without focus and a cancellation", async () => {
    renderEditor(widget({ status: "paused" }));
    const resume = page.getByRole("button", { name: "widget_admin_resume" });
    click(resume);
    await expect.element(page.getByRole("alertdialog")).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    await expect.element(resume).toHaveFocus();
  });

  test("a conflict compares the old and current rules and requires a fresh review", async () => {
    const first = widget({ status: "paused", revision: 5 });
    const get = vi.fn(async () => ({
      ...first,
      revision: 6,
      access_review: { ...accessReview(), allowed_origins: ["https://new.example.org"] },
      allowed_origins: ["https://new.example.org"]
    }));
    const activate = vi.fn().mockRejectedValue(
      new EneoError("changed", "RESPONSE", 409, 0, {
        detail: { code: "widget_revision_conflict" }
      })
    );
    renderEditor(first, {}, { activate, get });
    await userEvent.click(page.getByRole("button", { name: "widget_admin_resume" }));
    expect(activate).not.toHaveBeenCalled();
    await userEvent.click(page.getByRole("button", { name: "widget_admin_review_confirm" }));
    await expect.element(page.getByText("widget_admin_review_changed")).toBeVisible();
    const dialog = page.getByRole("alertdialog");
    await expect.element(dialog.getByText("https://new.example.org")).toBeVisible();
    const previous = dialog.getByText("widget_admin_review_previous");
    await expect.element(dialog.getByText("https://www.kommun.se")).not.toBeVisible();
    await userEvent.click(previous);
    await expect.element(dialog.getByText("https://www.kommun.se")).toBeVisible();
    expect(activate).toHaveBeenCalledWith({ id: first.id, revision: 5, access_fingerprint: "abc" });
    expect(page.getByRole("button", { name: "widget_admin_review_confirm" }).query()).toBeNull();
    await userEvent.click(page.getByRole("button", { name: "widget_admin_review_reload" }));
    await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    expect(activate).toHaveBeenCalledTimes(1);
  });

  test("the specialist answer switch starts off and saves independently", async () => {
    const { update } = renderEditor(widget());
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_content/ }));
    const toggle = page.getByRole("switch", { name: "widget_admin_show_specialist_answers" });
    await expect.element(toggle).not.toBeChecked();
    await userEvent.click(toggle);
    await vi.waitFor(() =>
      expect(update).toHaveBeenCalledWith(
        expect.objectContaining({
          update: expect.objectContaining({ show_specialist_answers: true })
        })
      )
    );
  });

  test("pause remains visible when its separate readiness check fails", async () => {
    const current = widget();
    const paused = { ...current, status: "paused", activation_blockers: ["package_not_checked"] };
    const pause = vi.fn().mockResolvedValue(paused);
    const get = vi.fn().mockRejectedValue(new Error("read temporarily unavailable"));
    renderEditor(current, {}, { pause, get });
    click(page.getByRole("button", { name: "widget_admin_pause" }));
    await vi.waitFor(() => expect(get).toHaveBeenCalledWith({ id: current.id }));
    await expect
      .element(page.getByText("widget_admin_status_paused", { exact: true }))
      .toBeVisible();
    const status = page.getByRole("region", { name: "widget_admin_status", exact: true });
    await expect
      .element(status.getByText("widget_admin_blocker_package_not_checked"))
      .toBeVisible();
    await expect
      .element(status.getByRole("button", { name: "widget_admin_resume" }))
      .toHaveAttribute("aria-disabled", "true");
  });

  test("an edit made while the widget pauses is saved with the revision the pause returned", async () => {
    const current = widget({ revision: 3 });
    let finishPause!: (paused: Widget) => void;
    const pause = vi.fn(() => new Promise<Widget>((resolve) => (finishPause = resolve)));
    const { update } = renderEditor(current, {}, { pause });
    click(page.getByRole("button", { name: "widget_admin_pause" }));
    await vi.waitFor(() => expect(pause).toHaveBeenCalledTimes(1));

    // Typed while the pause is still in flight: it waits for the new revision.
    await userEvent.fill(page.getByLabelText("name", { exact: true }), "Kaffe och te");
    await new Promise((resolve) => setTimeout(resolve, 1500));
    expect(update).not.toHaveBeenCalled();

    finishPause({ ...current, status: "paused", revision: 7 });
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 3000 });
    expect(update).toHaveBeenLastCalledWith({
      widget: { id: current.id },
      update: { name: "Kaffe och te", revision: 7 }
    });
    await expect.element(page.getByLabelText("name", { exact: true })).toHaveValue("Kaffe och te");
  });

  test.each(["upload", "copy"])("clearing a persona releases a late avatar %s", async (source) => {
    let complete!: (icon: { id: string }) => void;
    icons.upload.mockClear().mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          complete = resolve;
        })
    );
    icons.delete.mockClear();
    const { update } = renderEditor(
      widget({ persona: { name: "Robo", avatar_icon_id: null, avatar_in_launcher: false } }),
      { icon_id: "assistant-icon" }
    );
    if (source === "copy") {
      await userEvent.click(
        page.getByRole("button", { name: "widget_admin_persona_use_assistant_icon" })
      );
    } else {
      const file = document.querySelector<HTMLInputElement>("#widget-persona-avatar-input")!;
      const transfer = new DataTransfer();
      transfer.items.add(new File(["x"], "avatar.png", { type: "image/png" }));
      file.files = transfer.files;
      file.dispatchEvent(new Event("change", { bubbles: true }));
    }
    await vi.waitFor(() => expect(icons.upload).toHaveBeenCalledTimes(1));
    await userEvent.fill(page.getByLabelText("widget_admin_persona_name", { exact: true }), "");
    complete({ id: "unused-icon" });
    await vi.waitFor(() => expect(icons.delete).toHaveBeenCalledWith({ id: "unused-icon" }));
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 3000 });
    expect(update.mock.calls[0][0].update.persona).toMatchObject({
      name: "",
      avatar_icon_id: null
    });
  });

  test("an active widget with something to fix says so on the Publish tab", async () => {
    renderEditor(widget({ activation_blockers: ["target_not_published"] }));
    await expect
      .element(
        page.getByRole("tab", { name: /widget_admin_tab_publish.*widget_admin_tab_issues_one/ })
      )
      .toBeVisible();
    await expect.element(page.getByText("widget_admin_active_issues_title")).toBeVisible();
  });

  test("a healthy active widget has no badge", async () => {
    renderEditor(widget());
    await expect
      .element(page.getByRole("tab", { name: "widget_admin_tab_publish", exact: true }))
      .toBeVisible();
  });

  test("a blank name is flagged at the field and never sent", async () => {
    const { update } = renderEditor(widget());
    const name = page.getByLabelText("name", { exact: true });
    await userEvent.fill(name, "  ");
    await expect.element(name).toHaveAttribute("aria-invalid", "true");
    await expect.element(name).toHaveAccessibleDescription(/widget_admin_name_required/);
    await new Promise((resolve) => setTimeout(resolve, 800));
    expect(update).not.toHaveBeenCalled();
  });

  test("a live widget's disclosure cannot be emptied: it stays in the field and is not sent", async () => {
    const { update } = renderEditor(widget());
    const subtitle = page.getByLabelText("widget_admin_text_subtitle", { exact: true });
    await userEvent.clear(subtitle);
    await expect.element(subtitle).toHaveAttribute("aria-invalid", "true");
    await expect
      .element(subtitle)
      .toHaveAccessibleDescription(/widget_admin_blocker_subtitle_empty/);
    await new Promise((resolve) => setTimeout(resolve, 800));
    expect(update).not.toHaveBeenCalled();
  });

  // Required texts retain their invalid draft; leaving treats them alike.
  test("an incomplete colour counts as unsaved until it is corrected", async () => {
    const { update } = renderEditor(widget());
    click(page.getByRole("tab", { name: "widget_admin_tab_appearance" }));
    const colour = page.getByRole("textbox", { name: "widget_admin_primary_color", exact: true });
    await userEvent.fill(colour, "#12");
    await expect.element(colour).toHaveAttribute("aria-invalid", "true");
    expect(leavingAsks()).toBe(true);
    // Cleared is held too: the primary colour has no empty value to save.
    await userEvent.clear(colour);
    await expect.element(colour).toHaveAttribute("aria-invalid", "true");
    expect(leavingAsks()).toBe(true);

    await userEvent.fill(colour, "#123456");
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 3000 });
    await vi.waitFor(() => expect(leavingAsks()).toBe(false));
  });

  test("a blank name, a held disclosure and a bad persona name all count as unsaved", async () => {
    renderEditor(widget());
    const name = page.getByLabelText("name", { exact: true });
    await userEvent.clear(name);
    await expect.element(name).toHaveAttribute("aria-invalid", "true");
    expect(leavingAsks()).toBe(true);
    await userEvent.fill(name, "Kontaktchatt");
    await expect.element(name).toHaveAttribute("aria-invalid", "false");
    await vi.waitFor(() => expect(leavingAsks()).toBe(false));

    // A live widget keeps its disclosure, so a blank one is held, not sent.
    const subtitle = page.getByLabelText("widget_admin_text_subtitle", { exact: true });
    await userEvent.clear(subtitle);
    await expect.element(subtitle).toHaveAttribute("aria-invalid", "true");
    expect(leavingAsks()).toBe(true);
    await userEvent.fill(subtitle, "AI");
    await vi.waitFor(() => expect(leavingAsks()).toBe(false));

    const persona = page.getByLabelText("widget_admin_persona_name", { exact: true });
    await userEvent.fill(persona, "1Robo");
    await expect.element(persona).toHaveAttribute("aria-invalid", "true");
    expect(leavingAsks()).toBe(true);
    await userEvent.fill(persona, "Robo");
    await vi.waitFor(() => expect(leavingAsks()).toBe(false), { timeout: 3000 });
  });

  test("a link or a question typed but not yet committed counts as unsaved", async () => {
    const { update } = renderEditor(widget());
    const link = page.getByLabelText("widget_admin_text_footer_link_url", { exact: true });
    await userEvent.fill(link, "https://www.kommun.se/personuppgifter");
    expect(leavingAsks()).toBe(true);
    expect(update).not.toHaveBeenCalled();
    await userEvent.tab();
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 3000 });
    expect(update.mock.lastCall![0].update).toMatchObject({
      texts: expect.objectContaining({ footer_link_url: "https://www.kommun.se/personuppgifter" })
    });
    await vi.waitFor(() => expect(leavingAsks()).toBe(false));

    await userEvent.click(page.getByRole("button", { name: "widget_admin_questions_add" }));
    const question = page.getByRole("textbox", { name: "widget_admin_questions_label" });
    // An empty new row is not an edit yet.
    expect(leavingAsks()).toBe(false);
    await userEvent.type(question, "Kontakt?");
    expect(leavingAsks()).toBe(true);
    await userEvent.tab();
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(2), { timeout: 3000 });
    expect(update.mock.lastCall![0].update).toMatchObject({
      texts: expect.objectContaining({ suggested_questions: ["Kontakt?"] })
    });
    await vi.waitFor(() => expect(leavingAsks()).toBe(false));
  });

  test("a website or a number typed but not yet committed counts as unsaved", async () => {
    const { update } = renderEditor(widget());
    click(page.getByRole("tab", { name: /widget_admin_tab_rules/ }));
    const origins = page.getByLabelText("widget_admin_allowed_origins", { exact: true });
    await userEvent.fill(origins, "https://www.kommun.se\nhttps://ny.kommun.se");
    expect(leavingAsks()).toBe(true);
    expect(update).not.toHaveBeenCalled();
    await userEvent.tab();
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 3000 });
    expect(update.mock.lastCall![0].update).toMatchObject({
      allowed_origins: ["https://www.kommun.se", "https://ny.kommun.se"]
    });
    await vi.waitFor(() => expect(leavingAsks()).toBe(false));

    const budget = page.getByLabelText("widget_admin_daily_budget", { exact: true });
    await userEvent.fill(budget, "5000");
    expect(leavingAsks()).toBe(true);
    await userEvent.tab();
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(2), { timeout: 3000 });
    expect(update.mock.lastCall![0].update).toMatchObject({
      limits: expect.objectContaining({ daily_token_budget: 5000 })
    });
    await vi.waitFor(() => expect(leavingAsks()).toBe(false));
    // Typing the saved value back is not an edit.
    await userEvent.fill(budget, "5000");
    expect(leavingAsks()).toBe(false);
  });

  test("a template taking the persona over releases a late avatar upload", async () => {
    let complete!: (icon: { id: string }) => void;
    icons.upload.mockClear().mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          complete = resolve;
        })
    );
    icons.delete.mockClear();
    const linked = widget({
      persona: { name: "Robo", avatar_icon_id: null, avatar_in_launcher: false },
      template: { id: "t1", name: "Kommunblå", locked_groups: [] }
    } as unknown as Partial<Widget>);
    const update = vi.fn(async ({ update: patch }: { update: Partial<Widget> }) => ({
      ...linked,
      ...patch
    }));
    const linkTemplate = vi.fn(async () => ({
      ...linked,
      persona: { name: "Kommunboten", avatar_icon_id: null, avatar_in_launcher: false },
      template: { id: "t1", name: "Kommunblå", locked_groups: ["persona"] },
      revision: 1
    }));
    const eneo = {
      widgets: {
        update,
        linkTemplate,
        previewToken: vi.fn(() => new Promise(() => {})),
        usage: vi.fn(() => new Promise(() => {}))
      }
    } as unknown as Eneo;
    render(WidgetEditor, {
      onReloaded: vi.fn(),
      widget: linked,
      assistant: {
        id: "a1",
        published: true,
        mcp_servers: [],
        icon_id: "assistant-icon"
      } as unknown as Assistant,
      eneo,
      isAdmin: true,
      policy: null,
      release: null
    });

    await userEvent.click(
      page.getByRole("button", { name: "widget_admin_persona_use_assistant_icon" })
    );
    await vi.waitFor(() => expect(icons.upload).toHaveBeenCalledTimes(1));

    // The template takes the persona over while the copy is still uploading.
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_appearance/ }));
    await userEvent.click(page.getByRole("button", { name: "widget_admin_template_reapply" }));
    await userEvent.click(
      page.getByRole("alertdialog").getByRole("button", { name: "widget_admin_template_reapply" })
    );
    await vi.waitFor(() => expect(linkTemplate).toHaveBeenCalledTimes(1));
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_content/ }));
    await expect
      .element(page.getByLabelText("widget_admin_persona_name", { exact: true }))
      .toBeDisabled();

    complete({ id: "unused-icon" });
    await vi.waitFor(() => expect(icons.delete).toHaveBeenCalledWith({ id: "unused-icon" }));
    await new Promise((resolve) => setTimeout(resolve, 800));
    expect(update).not.toHaveBeenCalled();
  });

  test("a template that repeats the saved persona name and locks it drops a refused name held before it", async () => {
    const linked = widget({
      persona: { name: "Robo", avatar_icon_id: null, avatar_in_launcher: false },
      template: { id: "t1", name: "Kommunblå", locked_groups: [] }
    } as unknown as Partial<Widget>);
    const update = vi.fn(async ({ update: patch }: { update: Partial<Widget> }) => ({
      ...linked,
      ...patch
    }));
    const linkTemplate = vi.fn(async () => ({
      ...linked,
      template: { id: "t1", name: "Kommunblå", locked_groups: ["persona"] },
      revision: 1
    }));
    const eneo = {
      widgets: {
        update,
        linkTemplate,
        previewToken: vi.fn(() => new Promise(() => {})),
        usage: vi.fn(() => new Promise(() => {}))
      }
    } as unknown as Eneo;
    render(WidgetEditor, {
      onReloaded: vi.fn(),
      widget: linked,
      assistant: { id: "a1", published: true, mcp_servers: [] } as unknown as Assistant,
      eneo,
      isAdmin: true,
      policy: null,
      release: null
    });

    const persona = page.getByLabelText("widget_admin_persona_name", { exact: true });
    await userEvent.fill(persona, "1Robo");
    await expect.element(persona).toHaveAttribute("aria-invalid", "true");
    expect(leavingAsks()).toBe(true);

    // The template's persona is the one saved before: only the lock changes.
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_appearance/ }));
    await userEvent.click(page.getByRole("button", { name: "widget_admin_template_reapply" }));
    await userEvent.click(
      page.getByRole("alertdialog").getByRole("button", { name: "widget_admin_template_reapply" })
    );
    await vi.waitFor(() => expect(linkTemplate).toHaveBeenCalledTimes(1));
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_content/ }));
    await expect.element(persona).toHaveValue("Robo");
    await expect.element(persona).toHaveAttribute("aria-invalid", "false");
    await expect.element(persona).toBeDisabled();
    await vi.waitFor(() => expect(leavingAsks()).toBe(false));
    expect(update).not.toHaveBeenCalled();
  });

  test("a refusal of the whole texts group is tied to every text field", async () => {
    const { update } = renderEditor(widget());
    update.mockRejectedValueOnce(
      new EneoError("raw", "RESPONSE", 422, 0, {
        detail: [{ loc: ["body", "texts"], type: "value_error", msg: "Invalid" }]
      })
    );
    const title = page.getByLabelText("widget_admin_text_title", { exact: true });
    await userEvent.fill(title, "Hej");
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 3000 });
    await expect.element(title).toHaveAccessibleDescription(/widget_admin_value_refused/);
    await expect
      .element(page.getByLabelText("widget_admin_text_footer", { exact: true }))
      .toHaveAccessibleDescription(/widget_admin_value_refused/);
  });

  test("the content cards are section headings", async () => {
    renderEditor(widget());
    await expect.element(page.getByRole("heading", { level: 2, name: "general" })).toBeVisible();
    await expect
      .element(page.getByRole("heading", { level: 2, name: "widget_admin_texts" }))
      .toBeVisible();
  });

  test.each(["allowed", "blocked", "pending"] as const)(
    "uses the server's %s decision for each resource, including hidden activity",
    async (state) => {
      renderEditor(
        widget({
          show_tool_activity: false,
          access_review: accessReview(
            [
              { kind: "collection", name: "Taxor", state: "allowed", grant: null },
              {
                kind: "tool",
                name: "Sök ärende",
                server_name: "Kommunens ärenden",
                state,
                grant: null
              },
              { kind: "web_search", name: "Sök", state: "unavailable", grant: null }
            ],
            true
          )
        }),
        { enabled_capabilities: ["image_generation"] }
      );
      await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_publish/ }));
      const access = page.getByRole("region", { name: "widget_admin_visitor_access" });
      await expect.element(access.getByText("widget_admin_visitor_access_never")).toBeVisible();
      await expect
        .element(access.getByRole("heading", { name: /widget_admin_review_assistant.*Kontakt/ }))
        .toBeVisible();
      const decision = (name: string) =>
        access.getByRole("list", { name: "widget_admin_access_" + name });
      await expect.element(decision("allowed").getByText("Taxor")).toBeVisible();
      await expect.element(decision(state).getByText("Sök ärende")).toBeVisible();
      await expect
        .element(decision(state).getByText(/widget_admin_kind_tool · Kommunens ärenden/))
        .toBeVisible();
      await expect.element(decision("unavailable").getByText("Sök", { exact: true })).toBeVisible();
      expect(access.element().querySelectorAll("ul[aria-label] > li")).toHaveLength(3);
      expect(access.getByText("widget_admin_visitor_access_hidden").elements()).toHaveLength(
        state === "allowed" ? 1 : 0
      );
    }
  );

  test("explains that hidden web search remains available through the specialist", async () => {
    renderEditor(
      widget({
        show_tool_activity: false,
        access_review: accessReview([
          { kind: "web_search", name: "Extern sökning", state: "allowed", grant: null }
        ])
      }),
      { enabled_capabilities: [] }
    );
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_publish/ }));
    await expect.element(page.getByText("widget_admin_visitor_access_hidden")).toBeVisible();
    await expect.element(page.getByText("widget_admin_never_outputs")).not.toBeVisible();
    await userEvent.click(page.getByText("widget_admin_visitor_access_never"));
    await expect.element(page.getByText("widget_admin_never_outputs")).toBeVisible();
  });

  test("usage is fetched when the Publish tab is opened, not while it is hidden", async () => {
    const { usage } = renderEditor(widget());
    await expect.element(page.getByRole("tab", { name: /widget_admin_tab_content/ })).toBeVisible();
    expect(usage).not.toHaveBeenCalled();
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_publish/ }));
    await vi.waitFor(() => expect(usage).toHaveBeenCalledTimes(1));
  });

  test("a linked template that locks nothing says so, not that nobody follows it", async () => {
    renderEditor(
      widget({
        template: { id: "t1", name: "Kommunblå", locked_groups: [] }
      } as unknown as Partial<Widget>)
    );
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_appearance/ }));
    await expect.element(page.getByText("widget_admin_template_locks_nothing")).toBeVisible();
    expect(document.body.textContent).not.toContain("widget_admin_template_linked_none");
  });

  test("detaching a template keeps a refused edit held at its field", async () => {
    const linked = widget({
      template: { id: "t1", name: "Kommunblå", locked_groups: [] }
    } as unknown as Partial<Widget>);
    const update = vi.fn(async () => {
      throw new EneoError("raw", "RESPONSE", 422, 0, {
        detail: [{ loc: ["body", "allowed_origins"], type: "value_error", msg: "Invalid" }]
      });
    });
    const detachTemplate = vi.fn(async () => ({ ...linked, template: null, revision: 1 }));
    const eneo = {
      widgets: {
        update,
        detachTemplate,
        previewToken: vi.fn(() => new Promise(() => {})),
        usage: vi.fn(() => new Promise(() => {}))
      }
    } as unknown as Eneo;
    render(WidgetEditor, {
      onReloaded: vi.fn(),
      widget: linked,
      assistant: { id: "a1", published: true, mcp_servers: [] } as unknown as Assistant,
      eneo,
      isAdmin: true,
      policy: null,
      release: null
    });

    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_rules/ }));
    const origins = page.getByLabelText("widget_admin_allowed_origins", { exact: true });
    await userEvent.fill(origins, "https://www.kommun.se\nhttps://ny.kommun.se");
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_appearance/ }));
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 3000 });

    await userEvent.click(page.getByRole("button", { name: "widget_admin_template_detach" }));
    await userEvent.click(
      page.getByRole("alertdialog").getByRole("button", { name: "widget_admin_template_detach" })
    );
    await vi.waitFor(() => expect(detachTemplate).toHaveBeenCalledTimes(1));

    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_rules/ }));
    const held = page.getByLabelText("widget_admin_allowed_origins", { exact: true });
    await expect.element(held).toHaveValue("https://www.kommun.se\nhttps://ny.kommun.se");
    await expect.element(held).toHaveAccessibleDescription(/widget_admin_origins_refused/);
  });

  // Linking copies the persona too, so a refused persona is moot afterwards;
  // a refused edit the release does not touch stays held.
  test("applying a template that locks the persona drops a refused persona but keeps other held edits", async () => {
    const linked = widget({
      template: { id: "t1", name: "Kommunblå", locked_groups: [] }
    } as unknown as Partial<Widget>);
    const refuse = (...loc: string[]) => ({
      loc: ["body", ...loc],
      type: "value_error",
      msg: "Invalid"
    });
    const update = vi.fn(async ({ update: patch }: { update: Partial<Widget> }) => {
      const detail = [
        ...("persona" in patch ? [refuse("persona", "name")] : []),
        ...("allowed_origins" in patch ? [refuse("allowed_origins")] : [])
      ];
      if (detail.length > 0) throw new EneoError("raw", "RESPONSE", 422, 0, { detail });
      return { ...linked, ...patch };
    });
    const linkTemplate = vi.fn(async () => ({
      ...linked,
      persona: { name: "Kommunboten", avatar_icon_id: null, avatar_in_launcher: false },
      template: { id: "t1", name: "Kommunblå", locked_groups: ["persona"] },
      revision: 1
    }));
    const eneo = {
      widgets: {
        update,
        linkTemplate,
        previewToken: vi.fn(() => new Promise(() => {})),
        usage: vi.fn(() => new Promise(() => {}))
      }
    } as unknown as Eneo;
    render(WidgetEditor, {
      onReloaded: vi.fn(),
      widget: linked,
      assistant: { id: "a1", published: true, mcp_servers: [] } as unknown as Assistant,
      eneo,
      isAdmin: true,
      policy: null,
      release: null
    });

    const personaName = page.getByLabelText("widget_admin_persona_name", { exact: true });
    await userEvent.fill(personaName, "Robo");
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 3000 });
    await expect.element(personaName).toHaveAccessibleDescription(/widget_admin_value_refused/);

    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_rules/ }));
    const origins = page.getByLabelText("widget_admin_allowed_origins", { exact: true });
    await userEvent.fill(origins, "https://www.kommun.se\nhttps://ny.kommun.se");
    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_appearance/ }));
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(2), { timeout: 3000 });

    await userEvent.click(page.getByRole("button", { name: "widget_admin_template_reapply" }));
    await userEvent.click(
      page.getByRole("alertdialog").getByRole("button", { name: "widget_admin_template_reapply" })
    );
    await vi.waitFor(() => expect(linkTemplate).toHaveBeenCalledTimes(1));
    await expect
      .element(
        page.getByText("widget_admin_template_locked_parts(widget_admin_template_lock_persona)")
      )
      .toBeVisible();

    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_content/ }));
    const lockedName = page.getByLabelText("widget_admin_persona_name", { exact: true });
    await expect.element(lockedName).toHaveValue("Kommunboten");
    await expect.element(lockedName).toBeDisabled();
    await expect.element(lockedName).toHaveAttribute("aria-invalid", "false");

    await userEvent.click(page.getByRole("tab", { name: /widget_admin_tab_rules/ }));
    const held = page.getByLabelText("widget_admin_allowed_origins", { exact: true });
    await expect.element(held).toHaveValue("https://www.kommun.se\nhttps://ny.kommun.se");
    await expect.element(held).toHaveAccessibleDescription(/widget_admin_origins_refused/);
  });
});
