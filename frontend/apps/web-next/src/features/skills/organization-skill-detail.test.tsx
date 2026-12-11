// @vitest-environment jsdom
import { replaceInstructionText } from "@/test/skill-instructions";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Schema } from "@/lib/api/models";
import { EneoApiError } from "@/lib/api/errors";
import { ORGANIZATION_SKILLS_KEY } from "./organization-skills";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/browser", () => ({ browserApi: { GET: get, POST: post } }));
vi.mock("use-intl", () => ({
  useTranslations: () => (key: string) => key,
  useLocale: () => "en"
}));

import { OrganizationSkillDetailPage } from "./organization-skill-detail-page";
import { OrganizationSkillExecution } from "./organization-skill-execution";
import { OrganizationSkillPublication } from "./organization-skill-publication";

const ok = (data: unknown) =>
  Promise.resolve({ data, response: new Response("{}", { status: 200 }) });
const currentRevision: Schema<"SkillRevisionPublic"> = {
  id: "rev-2",
  skill_id: "skill-1",
  revision_number: 2,
  display_name: "Reports",
  description: "Report search",
  instructions: "Search carefully",
  content_digest: "digest-2",
  created_by_user_id: "user-1",
  created_at: "2026-09-01T12:00:00Z"
};
const olderRevision = {
  ...currentRevision,
  id: "rev-1",
  revision_number: 1,
  instructions: "Search fast"
};
const skill = {
  id: "skill-1",
  display_name: "Reports",
  description: "Report search",
  slug: "reports",
  current_revision_id: "rev-2",
  current_revision_number: 2,
  current_revision: currentRevision,
  publication_state: "draft",
  published_revision_number: null,
  first_published_at: null,
  execution_blocked: false,
  removed_at: null,
  usage: { assistant_count: 0, app_count: 0, distinct_space_count: 0, personal_chat_pinned: false }
} as Schema<"OrganizationSkillPublic">;

beforeEach(() => {
  get.mockImplementation((path: string) => {
    if (path === "/api/v1/skills/organization/{skill_id}/") return ok(skill);
    if (path.endsWith("/revisions/"))
      return ok({ items: [currentRevision, olderRevision], next_cursor: null });
    if (path.endsWith("/revisions/{revision_id}/")) return ok(olderRevision);
    if (path.endsWith("/adoption/")) return ok({ summary: null, items: [], next_cursor: null });
    if (path.includes("execution-block")) return ok({ skill_id: skill.id, block: null });
    return ok({});
  });
  post.mockImplementation(() => ok(currentRevision));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
  return client;
}

describe("organisation skill detail", () => {
  it("announces the detached resources when removing from the detail page", async () => {
    const originalGet = get.getMockImplementation()!;
    get.mockImplementation((path: string) =>
      path === "/api/v1/skills/organization/{skill_id}/"
        ? ok({
            ...skill,
            usage: {
              assistant_count: 1,
              app_count: 1,
              distinct_space_count: 1,
              personal_chat_pinned: true
            }
          })
        : originalGet(path)
    );
    post.mockImplementation(() =>
      ok({
        removed_ids: [skill.id],
        detached: { assistant_count: 1, app_count: 1, personal_chat_count: 1 }
      })
    );
    show(<OrganizationSkillDetailPage skillId="skill-1" />);
    fireEvent.click((await screen.findAllByRole("button", { name: "ui_more_actions_for" }))[0]!);
    fireEvent.click(
      (await screen.findAllByRole("menuitem", { name: "organization_skills_remove_action" }))[0]!
    );
    const dialog = screen.getByRole("alertdialog");
    const detach = within(dialog).getByRole("checkbox", {
      name: /organization_skills_remove_detach_label/
    }) as HTMLInputElement;
    expect(detach.checked).toBe(false);
    fireEvent.click(detach);
    fireEvent.click(within(dialog).getByRole("button", { name: "skills_detach_known_and_remove" }));
    expect(
      await screen.findByText(
        /organization_skills_removed_detached_success.*organization_skills_removed_personal_chat_updated/
      )
    ).toBeTruthy();
  });
  it("keeps a restore conflict visible and compares its source with the refreshed current revision", async () => {
    let latest = skill;
    const originalGet = get.getMockImplementation()!;
    get.mockImplementation((path: string) =>
      path === "/api/v1/skills/organization/{skill_id}/" ? ok(latest) : originalGet(path)
    );
    post.mockRejectedValue(new EneoApiError("Changed meanwhile", { status: 409 }));
    const client = show(<OrganizationSkillDetailPage skillId="skill-1" />);
    fireEvent.click(
      (await screen.findAllByRole("button", { name: "skills_library_view_revision_aria" }))[1]!
    );
    await screen.findByText("Search fast");
    fireEvent.click(
      screen.getByRole("button", { name: "skills_library_restore_revision_from_preview" })
    );
    act(() => {
      latest = {
        ...skill,
        current_revision_id: "rev-3",
        current_revision_number: 3,
        current_revision: {
          ...currentRevision,
          id: "rev-3",
          revision_number: 3,
          instructions: "Concurrent revision"
        }
      };
      client.setQueryData([...ORGANIZATION_SKILLS_KEY, skill.id], latest);
    });
    await waitFor(() =>
      expect(screen.getByLabelText("skills_instructions_label").textContent).toBe(
        "Concurrent revision"
      )
    );
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "skills_library_restore_action"
      })
    );
    expect(await screen.findByText("Changed meanwhile")).toBeTruthy();
    const preview = await screen.findByRole("dialog");
    expect(within(preview).getByText("Search fast")).toBeTruthy();
    expect(within(preview).getByText("Concurrent revision")).toBeTruthy();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith(
      "/api/v1/skills/organization/{skill_id}/revisions/{source_revision_id}/restore/",
      {
        params: { path: { skill_id: "skill-1", source_revision_id: "rev-1" } },
        body: { reviewed_current_revision_id: "rev-2" }
      }
    );
  });

  it("allows an explicit restore with a visible warning about unsaved edits", async () => {
    show(<OrganizationSkillDetailPage skillId="skill-1" />);
    replaceInstructionText(
      await screen.findByLabelText("skills_instructions_label"),
      "Unsaved work"
    );
    fireEvent.click(
      (await screen.findAllByRole("button", { name: "skills_library_view_revision_aria" }))[1]!
    );
    await screen.findByText("Search fast");
    const restore = screen.getByRole("button", {
      name: "skills_library_restore_revision_from_preview"
    });
    expect(restore.hasAttribute("disabled")).toBe(false);
    fireEvent.click(restore);
    const dialog = screen.getByRole("alertdialog");
    expect(within(dialog).getByText("skills_library_restore_unsaved_warning")).toBeTruthy();
    expect(
      within(dialog)
        .getByRole("button", { name: "skills_library_restore_action" })
        .hasAttribute("disabled")
    ).toBe(false);
  });

  it("disables Stop as soon as requested and keeps a separate pending app receipt", async () => {
    let finish!: (value: unknown) => void;
    post.mockImplementation((path: string) =>
      path.endsWith("/publish/")
        ? ok({ ...skill, published_revision_number: 2, publication_state: "published" })
        : new Promise((resolve) => {
            finish = resolve;
          })
    );
    show(<OrganizationSkillPublication skill={skill} unsaved={false} />);
    fireEvent.click(screen.getByRole("button", { name: "organization_skills_publish_action" }));
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "organization_skills_publish_action"
      })
    );
    const stop = await screen.findByRole("button", { name: "organization_skills_rollout_stop" });
    fireEvent.click(stop);
    expect(stop.hasAttribute("disabled")).toBe(true);
    expect(
      screen.getByRole("table", { name: "organization_skills_rollout_apps_title" })
    ).toBeTruthy();
    expect(screen.getByText("organization_skills_rollout_apps_status_pending")).toBeTruthy();
    finish({
      data: {
        counts: { advanced: 1, concurrent_change: 0, incompatible: 0 },
        outcomes: [],
        next_cursor: "next"
      },
      response: new Response("{}")
    });
    await screen.findByRole("button", { name: "organization_skills_rollout_restart" });
    expect(post.mock.calls.some(([path]) => path.endsWith("apps/advance/"))).toBe(false);
  });

  it("saves a changed content version through the revision endpoint", async () => {
    show(<OrganizationSkillDetailPage skillId="skill-1" />);
    await screen.findByLabelText("skills_instructions_label");
    replaceInstructionText(
      screen.getByLabelText("skills_instructions_label"),
      " Search the archive "
    );
    fireEvent.click(screen.getByRole("button", { name: "skills_save_version" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/skills/organization/{skill_id}/revisions/", {
        params: { path: { skill_id: "skill-1" } },
        body: {
          display_name: "Reports",
          description: "Report search",
          instructions: "Search the archive"
        }
      })
    );
  });

  it("restores an older version only after confirming the current revision identity", async () => {
    post.mockImplementation(() =>
      ok({
        revision: { ...olderRevision, id: "rev-3", revision_number: 3 },
        created: true,
        restored_from_revision_number: 1
      })
    );
    show(<OrganizationSkillDetailPage skillId="skill-1" />);
    const viewButtons = await screen.findAllByRole("button", {
      name: "skills_library_view_revision_aria"
    });
    fireEvent.click(viewButtons[1]!);
    await screen.findByText("Search fast");
    fireEvent.click(
      screen.getByRole("button", { name: "skills_library_restore_revision_from_preview" })
    );
    const dialog = screen.getByRole("alertdialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "skills_library_restore_action" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        "/api/v1/skills/organization/{skill_id}/revisions/{source_revision_id}/restore/",
        {
          params: { path: { skill_id: "skill-1", source_revision_id: "rev-1" } },
          body: { reviewed_current_revision_id: "rev-2" }
        }
      )
    );
  });

  it("publishes the exact reviewed revision and respects opt-outs for binding updates", async () => {
    post.mockImplementation(() =>
      ok({ ...skill, publication_state: "published", published_revision_number: 2 })
    );
    show(<OrganizationSkillPublication skill={skill} unsaved={false} />);
    fireEvent.click(screen.getByRole("button", { name: "organization_skills_publish_action" }));
    const dialog = screen.getByRole("alertdialog");
    for (const checkbox of within(dialog).getAllByRole("checkbox")) fireEvent.click(checkbox);
    fireEvent.click(
      within(dialog).getByRole("button", { name: "organization_skills_publish_action" })
    );
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/skills/organization/{skill_id}/publish/", {
        params: { path: { skill_id: "skill-1" } },
        body: { expected_revision_id: "rev-2" }
      })
    );
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("keeps focus on a busy publish and publishes once", async () => {
    post.mockReturnValue(new Promise(() => {}));
    show(<OrganizationSkillPublication skill={skill} unsaved={false} />);
    fireEvent.click(screen.getByRole("button", { name: "organization_skills_publish_action" }));
    const dialog = screen.getByRole("alertdialog");
    for (const checkbox of within(dialog).getAllByRole("checkbox")) fireEvent.click(checkbox);
    const publish = within(dialog).getByRole("button", {
      name: "organization_skills_publish_action"
    });
    publish.focus();

    fireEvent.click(publish);

    const busy = await within(dialog).findByRole("button", { name: "saving" });
    expect(busy).toBe(publish);
    expect(busy.getAttribute("aria-busy")).toBe("true");
    expect(busy.hasAttribute("disabled")).toBe(false);
    expect(document.activeElement).toBe(busy);
    fireEvent.click(busy);
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("shows a missing reason at the field, which takes focus, before blocking", async () => {
    show(<OrganizationSkillExecution skillId="skill-1" />);
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_execution_block_action" })
    );
    const dialog = screen.getByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", {
      name: "organization_skills_execution_block_confirm"
    });
    // Never disabled: a disabled button says nothing about what is missing.
    expect((confirm as HTMLButtonElement).disabled).toBe(false);

    fireEvent.click(confirm);

    const reason = screen.getByLabelText("organization_skills_execution_reason_label");
    expect(reason.getAttribute("aria-invalid")).toBe("true");
    expect(reason.getAttribute("aria-describedby")).toContain("execution-change-reason-hint");
    expect(document.activeElement).toBe(reason);
    expect(post).not.toHaveBeenCalled();
  });

  it("records a reason and the reviewed block id when unblocking", async () => {
    const block = { id: "block-1", reason: "Incident", blocked_at: "2026-09-01T12:00:00Z" };
    post.mockImplementation((path: string) =>
      ok({ skill_id: skill.id, block: path.endsWith("/unblock") ? null : block })
    );
    show(<OrganizationSkillExecution skillId="skill-1" />);
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_execution_block_action" })
    );
    fireEvent.change(screen.getByLabelText("organization_skills_execution_reason_label"), {
      target: { value: " Incident " }
    });
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "organization_skills_execution_block_confirm"
      })
    );
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/settings/skills/{skill_id}/execution-block", {
        params: { path: { skill_id: "skill-1" } },
        body: { reason: "Incident" }
      })
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_execution_unblock_action" })
    );
    fireEvent.change(screen.getByLabelText("organization_skills_execution_reason_label"), {
      target: { value: "Resolved" }
    });
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "organization_skills_execution_unblock_confirm"
      })
    );
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        "/api/v1/settings/skills/{skill_id}/execution-block/unblock",
        {
          params: { path: { skill_id: "skill-1" } },
          body: { reason: "Resolved", expected_block_id: "block-1" }
        }
      )
    );
  });
});
