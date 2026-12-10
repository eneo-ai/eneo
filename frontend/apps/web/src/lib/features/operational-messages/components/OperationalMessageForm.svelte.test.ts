import { page, userEvent } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { describe, expect, test, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import "../../../../app.css";

import OperationalMessageForm from "./OperationalMessageForm.svelte";
import {
  toLocalInputValue,
  type MessageTargets,
  type OperationalMessageAdmin
} from "../operationalMessageForm";

const ADMIN_TARGETS: MessageTargets = {
  kind: "admin",
  models: [{ id: "model-1", name: "Llama" }]
};

function setup(
  initial: OperationalMessageAdmin | null = null,
  targets: MessageTargets = ADMIN_TARGETS
) {
  const onSubmit = vi.fn(async () => {});
  const onCancel = vi.fn();
  render(OperationalMessageForm, {
    initial,
    targets,
    submitLabel: "Create",
    onSubmit,
    onCancel
  });
  return {
    onSubmit,
    onCancel,
    message: page.getByLabelText(m.operational_messages_col_message()),
    start: page.getByLabelText(m.operational_messages_col_start()),
    end: page.getByLabelText(new RegExp(`^${m.operational_messages_col_end()}`)),
    noEnd: page.getByRole("switch", { name: m.operational_messages_no_end() }),
    submit: page.getByRole("button", { name: "Create" })
  };
}

describe("operational message form", () => {
  test("a new message starts now and needs an end", async () => {
    const before = toLocalInputValue(new Date());
    const form = setup();

    const start = (form.start.element() as HTMLInputElement).value;
    expect([before, toLocalInputValue(new Date())]).toContain(start);

    await form.message.fill("Planned maintenance");
    await form.submit.click();

    await expect.element(page.getByText(m.operational_messages_error_end_required())).toBeVisible();
    await expect.element(form.end).toHaveAttribute("aria-invalid", "true");
    expect(form.onSubmit).not.toHaveBeenCalled();
  });

  test("No end disables and clears the end, and sends no end", async () => {
    const form = setup();
    await form.message.fill("Planned maintenance");
    await form.end.fill("2030-01-01T10:00");

    await form.noEnd.click();

    await expect.element(form.end).toBeDisabled();
    await expect.element(form.end).toHaveValue("");

    await form.submit.click();
    expect(form.onSubmit).toHaveBeenCalledTimes(1);
    expect(form.onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({ message: "Planned maintenance", severity: "info", ends_at: null })
    );
  });

  test("an end before the start is refused", async () => {
    const form = setup();
    await form.message.fill("Planned maintenance");
    await form.start.fill("2030-01-01T10:00");
    await form.end.fill("2030-01-01T09:00");

    await form.submit.click();

    await expect
      .element(page.getByText(m.operational_messages_error_end_before_start()))
      .toBeVisible();
    expect(form.onSubmit).not.toHaveBeenCalled();
  });

  test("sends a warning with timezone-aware times", async () => {
    const form = setup();
    await form.message.fill("Upgrade tonight");
    await page.getByRole("radio", { name: m.operational_messages_severity_warning() }).click();
    await form.start.fill("2030-01-01T10:00");
    await form.end.fill("2030-01-01T12:30");

    await form.submit.click();

    expect(form.onSubmit).toHaveBeenCalledWith({
      message: "Upgrade tonight",
      severity: "warning",
      starts_at: new Date(2030, 0, 1, 10, 0).toISOString(),
      ends_at: new Date(2030, 0, 1, 12, 30).toISOString(),
      scope_type: "organisation",
      scope_id: null,
      show_in_public: false
    });
  });

  test("editing a message without an end opens with No end on", async () => {
    const form = setup({
      id: "message-1",
      message: "Ongoing disruption",
      severity: "warning",
      starts_at: new Date(2030, 0, 1, 10, 0).toISOString(),
      ends_at: null,
      status: "scheduled",
      scope_type: "organisation",
      scope_id: null,
      scope_name: null,
      space_id: null,
      show_in_public: false,
      created_by: null,
      created_at: "2026-11-18T10:00:00Z",
      updated_at: "2026-11-18T10:00:00Z"
    });

    await expect.element(form.message).toHaveValue("Ongoing disruption");
    await expect.element(form.noEnd).toBeChecked();
    await expect.element(form.end).toBeDisabled();

    await form.noEnd.click();
    await expect.element(form.end).toBeEnabled();
    await form.end.fill("2030-01-01T09:00");
    await userEvent.click(form.submit);
    await expect
      .element(page.getByText(m.operational_messages_error_end_before_start()))
      .toBeVisible();
  });

  test("a space admin targets one of the space's assistants, shown publicly by default", async () => {
    const form = setup(null, {
      kind: "space",
      spaceId: "space-1",
      assistants: [{ id: "assistant-1", name: "Bygglovsassistenten" }]
    });
    await form.message.fill("The register is down");
    await form.noEnd.click();
    const publicSwitch = page.getByRole("switch", {
      name: m.operational_messages_show_in_public()
    });
    await expect.element(publicSwitch).not.toBeChecked();

    await page
      .getByRole("radio", { name: m.operational_messages_target_option_assistant() })
      .click();
    await expect.element(publicSwitch).toBeChecked();

    await form.submit.click();
    await expect
      .element(page.getByText(m.operational_messages_error_assistant_required()))
      .toBeVisible();
    expect(form.onSubmit).not.toHaveBeenCalled();

    await page.getByLabelText(new RegExp(`^${m.operational_messages_assistant_label()}`)).click();
    await page.getByRole("option", { name: "Bygglovsassistenten" }).click();
    await form.submit.click();
    expect(form.onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        scope_type: "assistant",
        scope_id: "assistant-1",
        show_in_public: true
      })
    );
  });

  test("a message posted from a space keeps its target when an admin edits it", async () => {
    const form = setup({
      id: "message-2",
      message: "Slow answers",
      severity: "info",
      starts_at: new Date(2030, 0, 1, 10, 0).toISOString(),
      ends_at: null,
      status: "scheduled",
      scope_type: "space",
      scope_id: "space-1",
      scope_name: "Bygglov",
      space_id: "space-1",
      show_in_public: false,
      created_by: "space-admin@example.com",
      created_at: "2026-11-18T10:00:00Z",
      updated_at: "2026-11-18T10:00:00Z"
    });

    await expect
      .element(page.getByText(m.operational_messages_target_space({ name: "Bygglov" })))
      .toBeVisible();
    await expect
      .element(page.getByRole("radio", { name: m.operational_messages_target_option_model() }))
      .not.toBeInTheDocument();

    await form.submit.click();
    expect(form.onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({ scope_type: "space", scope_id: "space-1" })
    );
  });
});
