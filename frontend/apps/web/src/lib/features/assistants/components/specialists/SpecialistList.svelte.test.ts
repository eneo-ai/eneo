import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { readable } from "svelte/store";
import { describe, expect, it, vi } from "vitest";
import { m } from "$lib/paraglide/messages";

vi.mock("$lib/features/spaces/SpacesManager", () => ({
  getSpacesManager: () => ({
    refreshCurrentSpace: vi.fn(),
    state: {
      currentSpace: readable({
        personal: false,
        completion_models: [{ id: "tools", can_access: true, supports_tool_calling: true }],
        applications: {
          assistants: [
            {
              id: "barista",
              name: "Barista",
              description: "Coffee questions",
              published: false,
              permissions: ["publish"]
            },
            {
              id: "gardener",
              name: "Gardener",
              description: null,
              published: true,
              completion_model_id: "tools"
            },
            { id: "cook", name: "Cook", description: "Weeknight dinners" }
          ]
        }
      })
    }
  })
}));

vi.mock("$lib/features/api-keys/expiringKeysStore", () => ({
  getExpiringKeysStore: () => ({ forceRefresh: vi.fn() })
}));

import PublishingDialog from "$lib/features/publishing/components/PublishingDialog.svelte";
import SpecialistList from "./SpecialistList.svelte";

function specialists() {
  return [
    {
      id: "barista",
      handle: "Barista",
      default_description: "Coffee questions",
      user_description: null
    },
    {
      id: "gardener",
      handle: "Gardener",
      default_description: null,
      user_description: "Frost and sowing"
    }
  ];
}

const removeButton = (name: string) =>
  page.getByRole("button", { name: `${m.remove_specialist()} ${name}` });

describe("SpecialistList", () => {
  it("previews the effect on ordinary chats before saving", async () => {
    render(SpecialistList, {
      specialists: specialists(),
      assistantName: "Lead",
      preview: true,
      supportsTools: true
    });
    await expect
      .element(page.getByRole("status"))
      .toHaveTextContent(m.specialists_drafts_after_save({ names: "Barista" }));
    await removeButton("Gardener").click();
    await expect
      .element(page.getByRole("status"))
      .toHaveTextContent(m.specialists_none_available_after_save({ name: "Lead" }));
  });

  it("labels a draft before it is added", async () => {
    render(SpecialistList, { specialists: [], supportsTools: true });
    await page.getByRole("button", { name: m.add_specialist() }).click();
    await userEvent.keyboard("{Enter}");
    await expect
      .element(page.getByRole("option", { name: m.specialist_option_draft({ name: "Barista" }) }))
      .toBeVisible();
  });

  it("warns before saving only drafts with a tool model", async () => {
    render(SpecialistList, { specialists: specialists(), supportsTools: true });
    await removeButton("Gardener").click();
    await expect
      .element(page.getByRole("status"))
      .toHaveTextContent(m.specialists_all_drafts_warning());
    await removeButton("Barista").click();
    await expect.element(page.getByRole("status")).not.toBeInTheDocument();
  });

  it("does not warn about blocked chats when the assistant answers on its own", async () => {
    render(SpecialistList, { specialists: specialists().slice(0, 1), supportsTools: false });
    await expect
      .element(page.getByRole("status"))
      .toHaveTextContent(m.specialists_drafts_notice({ count: 1, total: 1 }));
  });

  it("marks the linked draft and clears the notice when it is removed", async () => {
    render(SpecialistList, { specialists: specialists() });
    await expect
      .element(page.getByRole("status"))
      .toHaveTextContent(m.specialists_drafts_notice({ count: 1, total: 2 }));
    await expect.element(page.getByText(m.draft(), { exact: true })).toBeVisible();
    await removeButton("Barista").click();
    await expect.element(page.getByRole("status")).not.toBeInTheDocument();
  });

  it.each([true, null, false])(
    "checks widget exposure when quick-publishing a linked draft (%s)",
    async (exposure) => {
      const getWidgetStatus = vi.fn(async () => {
        if (exposure === null) throw new Error("Status unavailable");
        return { serves_active_widget: false, exposed_on_publication: exposure };
      });
      render(SpecialistList, {
        specialists: specialists(),
        publishing: {
          getWidgetStatus,
          publish: vi.fn(),
          unpublish: vi.fn()
        }
      });
      expect(getWidgetStatus).not.toHaveBeenCalled();
      await page.getByRole("button", { name: m.publish(), exact: true }).click();
      const dialog = page.getByRole("dialog");
      await expect.element(dialog).toBeVisible();
      expect(getWidgetStatus).toHaveBeenCalledWith({ id: "barista" });
      if (exposure === false) {
        await expect
          .element(dialog.getByText(m.widget_specialist_publish_conditional()))
          .not.toBeInTheDocument();
        await expect
          .element(dialog.getByText(m.widget_specialist_publish_notice()))
          .not.toBeInTheDocument();
      } else {
        await expect
          .element(
            dialog.getByText(
              exposure
                ? m.widget_specialist_publish_notice()
                : m.widget_specialist_publish_conditional()
            )
          )
          .toBeVisible();
      }
    }
  );

  it("warns before unpublishing an assistant that serves a widget", async () => {
    render(PublishingDialog, {
      resource: { id: "gardener", name: "Gardener", published: true },
      resourceKind: "assistant",
      includeTrigger: true,
      endpoints: {
        getWidgetStatus: async () => ({ serves_active_widget: true, widget_exposure: "active" }),
        publish: vi.fn(),
        unpublish: vi.fn()
      }
    });
    await page.getByRole("button", { name: m.unpublish(), exact: true }).click();
    await expect
      .element(page.getByRole("dialog").getByText(m.widget_assistant_unpublish_warning()))
      .toBeVisible();
  });

  it("keeps keyboard focus in the list when a specialist is removed", async () => {
    render(SpecialistList, { specialists: specialists() });
    await expect
      .element(page.getByRole("button", { name: `${m.edit_specialist()} Barista` }))
      .toBeVisible();

    await removeButton("Barista").click();
    await expect.element(removeButton("Gardener")).toHaveFocus();

    await removeButton("Gardener").click();
    await expect.element(page.getByRole("button", { name: m.add_specialist() })).toHaveFocus();
    expect(page.getByRole("listitem").elements()).toHaveLength(0);
  });

  it("adds an assistant chosen with the keyboard", async () => {
    render(SpecialistList, { specialists: specialists() });

    await page.getByRole("button", { name: m.add_specialist() }).click();
    const dialog = page.getByRole("dialog");
    const picker = dialog.getByRole("button", { name: m.choose_a_specialist_to_add() });
    await expect.element(picker).toHaveFocus();

    await userEvent.keyboard("{Enter}");
    await expect.element(page.getByRole("option", { name: /Cook/ })).toBeVisible();
    await userEvent.keyboard("{ArrowDown}");
    await userEvent.keyboard("{Enter}");
    await expect.element(picker).toHaveTextContent("Cook");

    await dialog.getByRole("button", { name: m.add_specialist() }).click();
    await expect.element(page.getByRole("listitem").nth(2)).toHaveTextContent("Cook");
  });
});
