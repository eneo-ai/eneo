import { page } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { describe, expect, test, vi } from "vitest";
import { m } from "$lib/paraglide/messages";
import "../../../../app.css";

import OperationalMessagesManager from "./OperationalMessagesManager.svelte";
import type { OperationalMessageAdmin } from "../operationalMessageForm";

function message(overrides: Partial<OperationalMessageAdmin>): OperationalMessageAdmin {
  return {
    id: crypto.randomUUID(),
    message: "Message",
    severity: "info",
    starts_at: "2026-11-18T10:00:00Z",
    ends_at: null,
    status: "active",
    scope_type: "organisation",
    scope_id: null,
    scope_name: null,
    space_id: null,
    show_in_public: false,
    created_by: "admin@example.com",
    created_at: "2026-11-18T10:00:00Z",
    updated_at: "2026-11-18T10:00:00Z",
    ...overrides
  };
}

describe("operational messages list", () => {
  test("splits the messages by reach, counting the active ones", async () => {
    render(OperationalMessagesManager, {
      messages: [
        message({ message: "Upgrade on Saturday" }),
        message({
          message: "Llama is slow",
          scope_type: "model",
          scope_id: "model-1",
          scope_name: "Llama"
        }),
        message({
          message: "Register down",
          scope_type: "space",
          scope_id: "space-1",
          scope_name: "Bygglov",
          status: "ended",
          created_by: "space-admin@example.com"
        })
      ],
      targets: { kind: "admin", models: [] },
      splitByReach: true,
      emptyTitle: "Empty",
      emptyDescription: "Nothing here",
      save: vi.fn(),
      remove: vi.fn()
    });

    const organisationTab = page.getByRole("tab", {
      name: m.operational_messages_tab_count({
        label: m.operational_messages_tab_organisation(),
        count: 1
      })
    });
    const targetedTab = page.getByRole("tab", {
      name: m.operational_messages_tab_count({
        label: m.operational_messages_tab_targeted(),
        count: 1
      })
    });
    await expect.element(organisationTab).toHaveAttribute("aria-selected", "true");
    await expect.element(page.getByText("Upgrade on Saturday")).toBeVisible();
    await expect.element(page.getByText("Llama is slow")).not.toBeVisible();

    await targetedTab.click();
    await expect.element(page.getByText("Llama is slow")).toBeVisible();
    await expect.element(page.getByText("Register down")).toBeVisible();
    await expect
      .element(page.getByText(m.operational_messages_target_space({ name: "Bygglov" })))
      .toBeVisible();
    await expect.element(page.getByText("space-admin@example.com")).toBeVisible();
    await expect.element(page.getByText("Upgrade on Saturday")).not.toBeVisible();
  });
});
